"""
Flask app factory + rotas + Socket.IO setup.

Arquitetura:
- Endpoints `/` (HTML) e `/api/snapshot` (JSON) servem leitura.
- Endpoints `/api/control/*` recebem POST para ações sensíveis (pause/resume/
  close_all). Cada um exige sessão e o token dela (auth.csrf_guard) e modifica o bot.
- Socket.IO emite eventos `snapshot`, `position_opened`, `position_closed`,
  `regime_changed` quando o bot fala com `DashboardServer.emit_*()`.

O bot é passado como argumento da factory e fica em `app.config['BOT']`.
"""

from __future__ import annotations

import logging
import os
import secrets
from datetime import datetime, timedelta, timezone

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, session, url_for
from flask_socketio import SocketIO, disconnect, emit

from ..core.config import config, exchange_label
from ..core.martingale import set_pair_drain, set_pair_swap
from . import accounts, asaas, assistant_routes, auth, credits, forward_test, klines, terms, twofa, users, webpush, worker_supervisor
from .auth import login_required
from .data import (_deploy_info, collect_forward_test, collect_history, collect_live, collect_martingale, collect_positions,
                   collect_snapshot, collect_summary, income_since, income_totals)
from .platform import LAYOUTS, PlatformStore
from .security_alerts import LoginWatch
from . import api_usage

logger = logging.getLogger(__name__)


def _static_version(static_folder: str) -> str:
    sha = str(_deploy_info().get("deploy_sha") or "")[:12]
    if sha:
        return sha
    mtimes = [
        os.path.getmtime(os.path.join(root, f)) for root, _, files in os.walk(static_folder) for f in files
    ]
    return str(int(max(mtimes))) if mtimes else "0"


def create_app(bot) -> tuple[Flask, SocketIO]:
    """Cria o app Flask + SocketIO ligado ao bot dado."""
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )

    # Validação de configuração — recusa subir sem credenciais.
    username = str(getattr(config, "DASHBOARD_USERNAME", "") or "").strip()
    password = str(getattr(config, "DASHBOARD_PASSWORD", "") or "").strip()
    if not username or not password:
        raise RuntimeError(
            "Dashboard requer DASHBOARD_USERNAME e DASHBOARD_PASSWORD definidos. "
            "Defina via env vars antes de habilitar DASHBOARD_ENABLED."
        )

    secret_key = str(getattr(config, "DASHBOARD_SECRET_KEY", "") or "").strip()
    if not secret_key:
        secret_key = secrets.token_hex(32)
        logger.warning(
            "DASHBOARD_SECRET_KEY não definida — gerada uma nova chave aleatória "
            "(sessões invalidam a cada restart)."
        )

    app.config.update(
        SECRET_KEY=secret_key,
        DASHBOARD_USERNAME=username,
        DASHBOARD_PASSWORD=password,
        DASHBOARD_TRUST_PROXY=bool(getattr(config, "DASHBOARD_TRUST_PROXY", False)),
        TWOFA_REQUIRE_ADMIN=bool(getattr(config, "DASHBOARD_2FA_REQUIRE_ADMIN", True)),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=bool(getattr(config, "DASHBOARD_HTTPS", False)),
        PERMANENT_SESSION_LIFETIME=timedelta(days=int(getattr(config, "DASHBOARD_SESSION_DAYS", 30) or 30)),
        LOGIN_LIMITER=auth.LoginRateLimiter(),
        TWOFA_LIMITER=auth.LoginRateLimiter(window=5 * 60),   # 5 códigos errados em 5 min (por IP e por usuário)
        BOT=bot,
        # SocketIO em modo threading (sem eventlet/gevent) pra coexistir com
        # o threading nativo do bot sem monkey-patch do stdlib.
    )

    socketio = SocketIO(
        app,
        async_mode="threading",
        cors_allowed_origins="*",  # bind 127.0.0.1 default já restringe origem
        logger=False,
        engineio_logger=False,
    )

    # ?v= fixo por processo: lido UMA vez no boot (SHA do deploy; sem deploy_info,
    # o maior mtime da pasta static). Ler o mtime a cada request fazia o processo
    # antigo (template em memória) apontar pro JS novo que o rsync acabou de trocar
    # no disco, ~10s antes do restart — boot do JS quebrava até o reload.
    app.config["STATIC_VERSION"] = _static_version(app.static_folder)

    # Plataforma: users/accounts em SQLite próprio; usuário 1 / conta 1 vêm do .env (seed idempotente).
    # Hoje o único bot do processo é a conta 1; `BOTS` é o mapa conta → bot que as rotas resolvem.
    db_path = str(getattr(config, "PLATFORM_DB_PATH", "") or "").strip() or os.path.join(
        str(getattr(config, "RUNTIME_DIR", "runtime")), "platform.db")
    platform = PlatformStore(db_path, str(getattr(config, "PLATFORM_SECRET", "") or "") or secret_key)
    seeded = platform.seed_from_env(config)
    app.config["PLATFORM"] = platform
    app.config["LOGIN_WATCH"] = LoginWatch(platform)   # avisa os admins de ataque ao login
    app.config["SOCKETS"] = {}   # socket conectado → sid da sessão que o abriu (broadcast confere antes de cada envio)
    app.session_interface = auth.SessionCookies()
    app.config["BOTS"] = {seeded["account_id"] or 1: bot}

    @app.after_request
    def _html_no_store(response):
        # HTML (sem ?v=) ficava em cache após deploy: sidebar velha até hard reload.
        if response.mimetype == "text/html":
            response.headers["Cache-Control"] = "no-store"
        # o painel compara com o data-app-version da página e se recarrega após um deploy
        response.headers["X-App-Version"] = app.config["STATIC_VERSION"]
        return response

    @app.context_processor
    def _static_url():
        def static_url(filename):
            return url_for("static", filename=filename, v=app.config["STATIC_VERSION"])
        return {"static_url": static_url}

    app.before_request(auth.csrf_guard)
    _register_routes(app, socketio)
    klines.register(app)
    users.register(app)
    accounts.register(app)
    twofa.register(app)
    terms.register(app)
    asaas.register(app)
    assistant_routes.register(app)
    if webpush.enabled():
        webpush.register(app)
    _register_sockets(socketio)
    return app, socketio


# ----------------------------------------------------------------------
# Rotas HTTP
# ----------------------------------------------------------------------

def _register_routes(app: Flask, socketio: SocketIO) -> None:

    def account_bot(control: bool = False, admin_any: bool = False):
        """Bot da conta pedida (?account=N; default = a 1ª conta ativa do usuário logado). 404 se a conta
        não existe, está inativa ou não é visível ao usuário (admin vê todas; controle só na própria → 403). Conta com worker próprio (runtime/accounts/N) →
        WorkerAccount (arquivos do worker + control.json); sem bot nem worker → handle só-leitura
        (saldo/posições/fills direto da exchange), que com `control=True` responde 409."""
        user = auth.current_user()
        acc = requested_account(user)
        account_id = acc["id"]
        if control and acc["user_id"] != user["id"] and not (admin_any and user["role"] == "admin"):
            abort(403)   # admin observa a conta de terceiros, não controla (exceção: freio de mercado, página Clientes)
        if control and account_id not in app.config["BOTS"] and accounts.worker_runtime_dir(account_id) is None:
            abort(409)
        handle = account_handle(acc)
        if handle is None:
            abort(404)   # sem chaves não há o que ler
        return handle

    def requested_account(user):
        """Linha da conta pedida (?account=N; default = a 1ª ativa do usuário); 404 se não é visível a ele."""
        mine = [a for a in app.config["PLATFORM"].accounts_for(user["id"]) if a["active"]]
        raw = request.args.get("account")
        try:
            account_id = int(raw) if raw else (mine[0]["id"] if mine else 0)
        except ValueError:
            abort(400)
        acc = next((a for a in visible_accounts(user) if a["id"] == account_id), None)
        if acc is None:
            abort(404)
        return acc

    def visible_accounts(user):
        """Contas ativas que o usuário vê no seletor: as dele; admin vê todas (as de terceiros em modo observador)."""
        platform = app.config["PLATFORM"]
        rows = platform.all_accounts() if user["role"] == "admin" else platform.accounts_for(user["id"])
        # a conta do bot deste processo mostra o ambiente do processo (BITGET_DEMO), não a coluna do banco:
        # seletor, badge, data-acct-env, "DEMO · valores fictícios" e /api/accounts saem coerentes (#385 só cobria a API)
        env = "demo" if getattr(config, "BITGET_DEMO", False) else "prod"
        return [{**a, "environment": env} if a["id"] in app.config["BOTS"] else a for a in rows if a["active"]]

    def account_handle(acc):
        """Handle da conta já validada (sem auth: também usado pelo daemon do relatório diário): bot deste processo,
        WorkerAccount (runtime/accounts/N) ou só-leitura; None sem chaves."""
        account_id = acc["id"]
        if account_id in app.config["BOTS"]:
            return app.config["BOTS"][account_id]
        worker_dir = accounts.worker_runtime_dir(account_id)
        handles = app.config["HANDLES"]
        # handle só-leitura criado antes do worker aparecer é trocado pelo WorkerAccount
        if type(handles.get(account_id)) is not (accounts.WorkerAccount if worker_dir else accounts.ReadOnlyAccount):
            creds = app.config["PLATFORM"].account_credentials(account_id)
            if not all(creds.values()):
                return None
            # shortcut: missing_symbols do worker lidos ao criar o handle; par marcado depois aparece após restart do dashboard
            client = accounts.exchange_client(acc["exchange"], creds, acc["environment"], worker_dir)
            handles[account_id] = accounts.WorkerAccount(client, worker_dir, account_id) if worker_dir else accounts.ReadOnlyAccount(client)
            handles[account_id].account_created_ms = created_ms(acc)   # início do "desde o início" pelo extrato (collect_summary)
        return handles[account_id]

    app.config["ACCOUNT_BOT"] = account_bot   # outras rotas de conta (assistant_routes) resolvem a conta do mesmo jeito
    app.config["ACCOUNT_HANDLE"] = account_handle

    def user_layout(user):
        """Layout salvo do usuário; valor estranho cai na Órbita (padrão)."""
        return user.get("layout") if user.get("layout") in LAYOUTS else "orbita"

    @app.route("/")
    @login_required
    def index():
        user = auth.current_user()
        return render_template(
            "dashboard.html",
            environment="testnet" if getattr(config, "USE_TESTNET", False) else "mainnet",
            exchange_label=exchange_label(config, with_network=True),
            poll_interval=int(getattr(config, "DASHBOARD_POLL_INTERVAL_SECONDS", 5)),
            strategy=str(getattr(config, "STRATEGY", "pullback") or "pullback"),
            csrf_token=auth.csrf_token(),
            user=user,
            accounts=visible_accounts(user),
            bots={a["id"] for a in visible_accounts(user) if accounts.has_bot(a["id"])},
            proc=set(app.config["BOTS"]),   # conta do bot deste processo: a única que recebe eventos do socket
            assistant_enabled=bool(getattr(config, "ASSISTANT_ENABLED", False)),
            push_key=config.WEBPUSH_VAPID_PUBLIC if webpush.enabled() else "",   # vazio = sem botão, sem service worker
            require_2fa_admin=app.config["TWOFA_REQUIRE_ADMIN"],
            layout=user_layout(user),
        )

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if auth.has_session():
            return redirect(auth.safe_next(request.args.get("next")))
        error, status = None, 200
        if request.method == "POST":
            ip = auth.client_ip()
            limiter = app.config["LOGIN_LIMITER"]
            user = request.form.get("username", "")[:128]
            keys = (ip, f"user:{user}")
            if not auth.csrf_ok():
                error, status = "Sessão expirada, tente de novo.", 400
            elif limiter.blocked(*keys):
                logger.warning(f"Login do dashboard bloqueado por rate limit: ip={ip} usuário={user!r}")
                error, status = "Muitas tentativas. Aguarde 15 minutos.", 429
            elif (found := limiter.attempt(keys, lambda: auth.authenticate(user, request.form.get("password", "")))) is not None:
                if found.get("totp_enabled"):
                    # senha ok, falta o código: estado pendente na sessão (não é login) e a mesma tela mostra o passo 2
                    auth.reset_session(int(found["id"]))
                    session[auth.PENDING_KEY] = int(found["id"])
                    session["2fa_next"] = auth.safe_next(request.form.get("next"))
                    session["2fa_remember"] = bool(request.form.get("remember"))
                    return redirect("/login")
                auth.start_session(found, bool(request.form.get("remember")))
                logger.info(f"Login no dashboard: usuário={user!r} ip={ip}")
                return redirect(auth.safe_next(request.form.get("next")))
            else:
                logger.warning(f"Login do dashboard falhou: usuário={user!r} ip={ip}")
                app.config["LOGIN_WATCH"].password_failed(ip, user, limiter.blocked(*keys))
                error, status = "Usuário ou senha inválidos.", 200
        return render_template(
            "login.html",
            error=error,
            next=auth.safe_next(request.values.get("next")),
            csrf_token=auth.csrf_token(),
            username=request.form.get("username", "")[:128],
            blocked=status == 429,
            pending=bool(session.get(auth.PENDING_KEY)) and auth.session_alive() and request.method == "GET",
            environment="testnet" if getattr(config, "USE_TESTNET", False) else "mainnet",
            # antes do login não há usuário: o cookie (gravado ao trocar o layout) só escolhe a folha de estilo
            layout=request.cookies.get(users.LAYOUT_COOKIE) if request.cookies.get(users.LAYOUT_COOKIE) in LAYOUTS else "orbita",
        ), status

    @app.route("/logout", methods=["POST"])
    def logout():
        if auth.csrf_ok():
            auth.end_session()
        return redirect("/login")

    @app.route("/termos")
    @login_required
    def termos():
        """Termos de uso (docs/TERMOS.md) renderizados no cliente por assistant-md.js a partir de /api/docs/termos."""
        return render_template("termos.html", environment="testnet" if getattr(config, "USE_TESTNET", False) else "mainnet",
                               layout=user_layout(auth.current_user()))

    @app.route("/api/docs/termos")
    @login_required
    def docs_termos():
        from ..ai.assistant import _DOCS
        try:
            return Response((_DOCS / "TERMOS.md").read_text(encoding="utf-8"), mimetype="text/markdown; charset=utf-8")
        except OSError:
            abort(404)

    @app.route("/api/healthz")
    def healthz():
        # Health check público (sem auth) — útil para readiness probes.
        return jsonify({"ok": True})

    @app.route("/api/me")
    @login_required
    def me():
        user = auth.current_user()
        rows = [{**a, "has_bot": accounts.has_bot(a["id"])} for a in app.config["PLATFORM"].accounts_for(user["id"])]
        return jsonify({"user": user, "accounts": rows, "asaas": app.config.get("ASAAS_CLIENT") is not None, "pix_fee_brl": asaas.PIX_FEE_BRL,
                        "terms": terms.status(app.config["PLATFORM"], user["id"]),
                        "csrf": auth.csrf_token()})   # main.js renova o token da página antiga (outro login neste navegador)

    def created_ms(acc):
        return int(datetime.fromisoformat(acc["created_at"]).timestamp() * 1000)

    def exchange_income(acc, handle):
        """"7 dias" e "Desde o início" pelo extrato da corretora (trade + taxa + funding, líquido; dia UTC), não pelo
        banco de trades (que nasce no reset e perdia a noite anterior): o mesmo extrato cacheado do card de KPIs
        (`income_since`), somado por janela. (None, None) se o cliente não tem o método ou a chamada falhar."""
        from ..core.trade_store import trading_day_start
        rows = income_since(getattr(handle, "exchange", None), created_ms(acc))
        if rows is None:
            return None, None
        week = int((trading_day_start() - timedelta(days=6)).timestamp() * 1000)
        return round(income_totals(rows, week)["net"], 4), round(income_totals(rows)["net"], 4)

    def client_row(acc):
        """Linha da página Clientes: números que o painel já monta por conta (summary/positions/forward test/créditos).
        Hoje, 7 dias e Desde o início saem do extrato da corretora; o que não existe para conta só-leitura (drawdown,
        nível) fica None ("—" no painel)."""
        row = {"id": acc["id"], "label": acc["label"], "owner": acc["owner"], "user_id": acc["user_id"],
               "environment": acc["environment"], "has_bot": accounts.has_bot(acc["id"]), "readonly": True, "status": "sem chaves",
               "equity": None, "pnl_today": None, "pnl_7d": None, "pnl_total": None, "drawdown_pct": None,
               "positions": None, "max_level": None, "credits": credits.summary(app.config["PLATFORM"], acc["id"])["balance"],
               "defensive": None}
        handle = account_handle(acc)
        if handle is None:
            return row
        try:
            s = collect_summary(handle)
            positions = collect_positions(handle)
        except Exception as exc:
            logger.warning(f"Clientes: conta {acc['id']} indisponível: {exc}")
            row["status"] = "indisponível"
            return row
        row["readonly"] = bool(getattr(handle, "readonly", False))
        row["defensive"] = (getattr(handle, "breaker", None) or {}).get("active") if not row["readonly"] else None
        row.update(status="só leitura" if row["readonly"] else "pausado" if s["paused"] else "rodando" if s["running"] else "parado",
                   equity=s.get("last_balance"), pnl_today=s.get("daily_pnl"), positions=len(positions))
        row["pnl_7d"], row["pnl_total"] = exchange_income(acc, handle)
        if row["readonly"]:
            return row
        row["drawdown_pct"] = collect_forward_test(handle, s).get("drawdown_pct")
        mart = collect_martingale(handle, positions, s)
        # nível por perna: do runner (bot deste processo) ou do bot_state do worker (martingale_legs)
        legs = (mart or {}).get("legs") or [leg for sides in (getattr(handle, "martingale_legs", None) or {}).values() for leg in sides.values()]
        row["max_level"] = max((int(leg["level"]) for leg in legs if leg.get("quantity") or leg.get("qty")), default=None)
        return row

    clients_cache = {"at": float("-inf"), "rows": [], "running": set(), "updated_at": None}

    @app.route("/api/admin/clients")
    @auth.admin_required
    def admin_clients():
        """Uma linha por conta ativa (todas; só admin). Cache de 10 s: a montagem lê a exchange de cada conta."""
        import time
        if time.monotonic() - clients_cache["at"] > 10:
            running, cap = worker_supervisor.running_workers(), worker_supervisor.max_workers()
            rows = [{**client_row(a), "worker_state": worker_supervisor.worker_state(a, running, cap - len(running), app.config["BOTS"])}
                    for a in visible_accounts(auth.current_user())]
            clients_cache.update(at=time.monotonic(), rows=rows, running=running, workers={"running": len(running), "max": cap},
                                 updated_at=datetime.now(timezone.utc).isoformat())
        return jsonify({"ok": True, "clients": clients_cache["rows"], "workers": clients_cache["workers"],
                        "bitget": api_usage.overview(clients_cache["running"]), "updated_at": clients_cache["updated_at"]})

    @app.route("/api/admin/credits")
    @auth.admin_required
    def admin_credits():
        """Página Créditos (só admin): totais + uma linha por conta de cliente (credits.admin_overview). Cache de 10 s."""
        return jsonify({"ok": True, **credits.admin_overview_cached(app.config["PLATFORM"])})

    @app.route("/api/snapshot")
    @login_required
    def snapshot():
        return jsonify(collect_snapshot(account_bot()))

    @app.route("/api/live")
    @login_required
    def live():
        bot = account_bot()
        # fora do live_payload de propósito: ele também vai no evento do socket, e o aviso é só do dono e do admin
        return jsonify({**live_payload(bot), "key_withdraw": requested_account(auth.current_user())["key_withdraw"]})

    def live_payload(bot):
        """collect_live + créditos: worker consome ciclos (≤1×/min); bot deste processo só o resumo (isenta/demo).
        Usado pelo /api/live e pelo snapshot do socket, senão o card Créditos some na conta do processo."""
        data = collect_live(bot, accounts.process_scores())
        data["stop"] = accounts.portfolio_stop(app.config["PLATFORM"], bot, data)   # piso real do stop (Resumo e painel de risco)
        stop = data["stop"]
        if stop:   # "Teste ao vivo" mede a queda contra o mesmo limite (e não contra o padrão de 20% do Donchian)
            data["forward_test"] = forward_test.with_dd_limit(data.get("forward_test"), stop["limit_pct"], stop["floor_usd"])
        if isinstance(bot, accounts.WorkerAccount):
            own = bot.account_id
            data["credits"] = credits.settle_throttled(app.config["PLATFORM"], bot.account_id, bot.runtime_dir)
        else:
            own = next((i for i, b in app.config["BOTS"].items() if b is bot), None)
            if own is not None:
                data["credits"] = credits.summary(app.config["PLATFORM"], own)
        if own:   # moedas que o dono tirou do robô (página Moedas): o painel marca "bloqueada" nas posições dessas moedas
            try:
                data["blocked_coins"] = app.config["PLATFORM"].account_blocked(own)
                data["blocked_all"] = app.config["PLATFORM"].account_blocked_all(own)   # marca: toda moeda bloqueada
            except Exception as exc:
                logger.warning(f"Moedas bloqueadas da conta {own} indisponíveis: {exc}")
            try:   # moeda inicial: sem escolha o painel abre o aviso e trava o play
                data["start_coin"] = accounts.start_coin_status(app.config["PLATFORM"], own, bot)
            except Exception as exc:
                logger.warning(f"Moeda inicial da conta {own} indisponível: {exc}")
        return data
    app.config["LIVE_PAYLOAD"] = live_payload

    @app.route("/api/history")
    @login_required
    def history():
        return jsonify(collect_history(account_bot()))

    @app.route("/api/summary")
    @login_required
    def summary():
        return jsonify(collect_summary(account_bot()))

    @app.route("/api/market/<symbol>")
    @login_required
    def market(symbol: str):
        from .market import fetch_market
        try:
            return jsonify(fetch_market(symbol, request.args.get("interval", "1h")))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            logger.warning(f"Mercado {symbol} indisponível: {exc}")
            return jsonify({"ok": False, "error": "Bitget não respondeu"}), 502

    @app.route("/api/market/mini")
    @login_required
    def market_mini():
        """Preço, variação 24h e sparkline (velas 4h) de vários pares de uma vez — visão geral."""
        from ..ai import market_read
        from . import market
        syms = [x for x in str(request.args.get("symbols") or "").split(",") if x]
        try:
            trend = market.fetch_btc_trend()
            try:
                read = market_read.current(trend)
            except Exception as exc:   # leitura da IA é enfeite: nunca derruba as cotações
                logger.warning(f"Leitura do mercado indisponível: {exc}")
                read = None
            return jsonify({"ok": True, "symbols": market.fetch_mini(syms), "btc_trend": trend, "market_read": read})
        except Exception as exc:
            logger.warning(f"Mercado (mini) indisponível: {exc}")
            return jsonify({"ok": False, "error": "Bitget não respondeu"}), 502

    @app.route("/api/fills")
    @login_required
    def fills():
        from .fills import collect_fills, fills_csv
        bot, account_id = account_bot(), requested_account(auth.current_user())["id"]
        try:
            data, everything = collect_fills(bot, account_id, request.args)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except LookupError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 501
        except Exception as exc:
            logger.warning(f"Fills indisponíveis: {exc}")
            return jsonify({"ok": False, "error": "a exchange não respondeu"}), 502
        if request.args.get("format") == "csv":
            body = fills_csv(everything)
            return Response(body, mimetype="text/csv",
                            headers={"Content-Disposition": f"attachment; filename=fills_{data['from']}_{data['to']}.csv"})
        return jsonify(data)

    @app.route("/api/pnl_report")
    @login_required
    def pnl_report():
        from .pnl_report import build_report
        return jsonify(build_report(account_bot(), request.args.get("from"), request.args.get("to"), request.args.get("days")))

    @app.route("/api/tax_report")
    @login_required
    def tax_report():
        """Relatório Impostos: ?year=2026; &format=csv (mês a mês) ou &format=entries (lançamento por lançamento).
        Só lê o que a thread income-ledger guardou: não fala com a corretora, então vale para conta sem chaves."""
        from .tax_report import build_report, entries_csv, months_csv
        platform, acc = app.config["PLATFORM"], requested_account(auth.current_user())
        try:
            raw = request.args.get("year")
            report = build_report(platform, acc, int(raw) if raw else None)
        except ValueError:
            return jsonify({"ok": False, "error": "não há dados guardados deste ano"}), 400
        kind = request.args.get("format")
        if kind not in ("csv", "entries"):
            return jsonify(report)
        body = months_csv(report) if kind == "csv" else entries_csv(platform, acc, report["year"])
        name = f"{'TESTE_' if report['test'] else ''}impostos_{report['year']}_conta{acc['id']}_{'meses' if kind == 'csv' else 'lancamentos'}.csv"
        return Response(body, mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={name}"})

    @app.route("/api/fees")
    @login_required
    def fees():
        """Aba Taxas: maker/taker da conta + funding por par operado (cache 5 min, fail-open)."""
        from .fees import build_fees
        return jsonify(build_fees(account_bot()))

    @app.route("/api/simulation")
    @login_required
    def simulation():
        """Simulação de renda: ?target_brl=6000&fx=5.94&days=30 (ou target_daily=US$ como override) &capital=US$.
        Só contas com bot/TradeStore (a amostra é o P&L do martingale desde o reset de banca)."""
        from ..core.trade_store import pnl_since_ms
        from .fx import usd_brl
        from .simulation import measure, simulate
        bot = account_bot()
        store = getattr(bot, "trade_store", None)
        if store is None:
            return jsonify({"ok": False, "error": "esta conta não tem bot neste processo: sem trades do martingale para medir"}), 400
        a = request.args

        def num(key, default):
            try:
                return float(a[key]) if a.get(key) else default
            except ValueError:
                abort(400)
        fx = num("fx", None) or usd_brl().get("usd_brl")
        summary = collect_summary(bot)
        capital = num("capital", None) or float(summary.get("last_balance") or 0.0)
        stats = measure(store, pnl_since_ms())
        if stats is None:
            return jsonify({"ok": False, "error": "nenhum trade fechado do martingale desde o reset de banca"}), 400
        runner = getattr(bot, "martingale", None)
        if hasattr(runner, "stop_floor"):
            stop_usd = runner.peak - runner.stop_floor()
        else:   # worker: a regra do perfil da conta, não a env deste processo
            stop = accounts.portfolio_stop(app.config["PLATFORM"], bot, {"summary": summary})
            if stop:
                stop_usd = stop["limit_usd"]
            elif isinstance(bot, accounts.WorkerAccount):
                stop_usd = 0.0   # worker sem pico gravado: stop desconhecido (a tela não mostra stop)
            else:
                stop_usd = float(getattr(config, "MARTINGALE_STOP_LOSS_USDT", 0.0) or 0.0)
        return jsonify({"ok": True, "stats": stats, **simulate(
            stats, capital, target_daily=num("target_daily", None), days_per_month=int(num("days", 30)),
            fx=fx, target_brl=num("target_brl", 6000.0), reserve_pct=num("reserve", 20.0), stop_usd=max(0.0, stop_usd),
            profile=app.config["PLATFORM"].account_profile(plan_account_id()))})

    def plan_account_id() -> int:
        """Conta do plano: ?account=N validado por account_bot(), senão a 1ª conta ativa do usuário."""
        raw = request.args.get("account")
        if raw:
            return int(raw)
        return next(a["id"] for a in app.config["PLATFORM"].accounts_for(auth.current_user()["id"]) if a["active"])

    def plan_payload(bot, account_id: int):
        """Plano da conta + estado calculado com a equity atual e a taxa %/dia observada; marca `reached`
        na 1ª vez e avisa no Telegram (se o bot tiver notifier habilitado) ao virar reached/pronto pra sacar."""
        from ..core.trade_store import pnl_since_ms
        from .plan import observed_daily_pct, plan_state
        from .simulation import measure
        platform = app.config["PLATFORM"]
        plan = platform.plan_for(account_id)
        if plan is None:
            return {"ok": True, "plan": None}
        equity = float(collect_summary(bot).get("last_balance") or 0.0)
        store = getattr(bot, "trade_store", None)
        stats = measure(store, pnl_since_ms()) if store is not None else None
        st = plan_state(plan, equity, observed_daily_pct(stats, equity), profile=platform.account_profile(account_id))
        changes = {}
        if st["reached"] and plan["status"] == "active":
            changes.update(status="reached", reached_at=datetime.now(timezone.utc).isoformat())
        tg = getattr(bot, "telegram", None)
        if st["reached"] and not plan["notified_reached"]:
            changes["notified_reached"] = 1
            if tg is not None:
                tg.send_message(f"🎯 Plano de saque: reserva de ${st['reserve_floor_usd']:,.2f} (capital ${plan['required_capital_usd']:,.2f} "
                                f"+ stop da faixa + {st['reserve_pct']:g}%) atingida. Equity ${equity:,.2f}.")
        if st["ready_to_withdraw"] and not plan["notified_ready"]:
            changes["notified_ready"] = 1
            if tg is not None:
                tg.send_message(f"💸 Plano de saque: pronto para sacar ${st['withdrawable_usd']:,.2f} "
                                f"(meta ${plan['monthly_target_usd']:,.2f}/mês). A reserva de ${st['reserve_floor_usd']:,.2f} "
                                f"(capital + stop da faixa + {st['reserve_pct']:g}%) fica na corretora.")
        if changes:
            platform.update_plan(plan["id"], **changes)
            plan.update(changes)
        return {"ok": True, "plan": {**plan, "state": st}}

    @app.route("/api/plan", methods=["GET", "POST", "DELETE"])
    @login_required
    def plan():
        bot = account_bot()
        account_id = plan_account_id()
        platform = app.config["PLATFORM"]
        if request.method == "DELETE":
            platform.cancel_plan(account_id)
            return jsonify({"ok": True, "plan": None})
        if request.method == "POST":
            p = request.get_json(silent=True) or {}
            try:
                fields = {k: float(p[k]) for k in ("daily_target_usd", "monthly_target_usd", "required_capital_usd")}
                fields["days_per_month"] = int(p.get("days_per_month") or 30)
                fields["monthly_target_brl"] = float(p["monthly_target_brl"]) if p.get("monthly_target_brl") is not None else None
                fields["fx_at_creation"] = float(p["fx"]) if p.get("fx") is not None else None
                fields["reserve_pct"] = float(p["reserve_pct"]) if p.get("reserve_pct") is not None else 20.0
            except (KeyError, TypeError, ValueError):
                return jsonify({"ok": False, "error": "payload da simulação incompleto"}), 400
            if not 0 <= fields["reserve_pct"] <= 100:
                return jsonify({"ok": False, "error": "reserva de segurança precisa estar entre 0 e 100%"}), 400
            if fields["required_capital_usd"] <= 0 or fields["daily_target_usd"] <= 0:
                return jsonify({"ok": False, "error": "a simulação não tem capital necessário positivo: nada a monitorar"}), 400
            platform.create_plan(account_id, **fields)
        return jsonify(plan_payload(bot, account_id))

    @app.route("/api/plan/withdraw", methods=["POST"])
    @login_required
    def plan_withdraw():
        bot = account_bot()
        account_id = plan_account_id()
        platform = app.config["PLATFORM"]
        current = platform.plan_for(account_id)
        if current is None:
            return jsonify({"ok": False, "error": "esta conta não tem plano ativo"}), 404
        p = request.get_json(silent=True) or {}
        try:
            amount = float(p["amount_usd"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"ok": False, "error": "amount_usd inválido"}), 400
        if amount <= 0:
            return jsonify({"ok": False, "error": "amount_usd precisa ser positivo"}), 400
        at = str(p.get("at") or datetime.now(timezone.utc).isoformat())
        # zera o ciclo: o próximo "pronto pra sacar" avisa de novo
        platform.update_plan(current["id"], last_withdraw_at=at, notified_ready=0,
                             withdrawals=current["withdrawals"] + [{"at": at, "amount_usd": round(amount, 2)}])
        return jsonify(plan_payload(bot, account_id))

    @app.route("/api/control/pause", methods=["POST"])
    @login_required
    @auth.require_2fa_code
    def pause():
        bot = account_bot(control=True)
        bot.paused = True
        logger.info("⏸️  Bot pausado via dashboard")
        broadcast(app, socketio, "control_changed", {"paused": True})
        return jsonify({"ok": True, "paused": True})

    @app.route("/api/control/resume", methods=["POST"])
    @login_required
    @auth.require_2fa_code
    def resume():
        bot = account_bot(control=True)
        own = bot.account_id if isinstance(bot, accounts.WorkerAccount) else next((i for i, b in app.config["BOTS"].items() if b is bot), None)
        st = accounts.start_coin_status(app.config["PLATFORM"], own, bot) if own else None
        if st and st["needed"]:
            return jsonify({"ok": False, "error": "escolha a moeda inicial antes de dar play"}), 409
        bot.paused = False
        logger.warning("▶️ Bot retomado via dashboard /api/control/resume")
        broadcast(app, socketio, "control_changed", {"paused": False})
        return jsonify({"ok": True, "paused": False})

    @app.route("/api/control/defensive", methods=["POST"])
    @login_required
    @auth.require_2fa_code
    def defensive():
        """Freio de mercado manual (JSON {on}): bot deste processo direto no runner; worker via control.json.
        Dono como pause/resume; admin também em conta de terceiros (página Clientes)."""
        bot = account_bot(control=True, admin_any=True)
        on = bool((request.get_json(silent=True) or {}).get("on", True))
        try:
            bot.defensive = on
        except LookupError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 409
        clients_cache["at"] = float("-inf")   # a coluna Freio da página Clientes reflete já no próximo load
        broadcast(app, socketio, "control_changed", {"defensive": on})
        return jsonify({"ok": True, "defensive": on})

    @app.route("/api/control/close_all", methods=["POST"])
    @login_required
    @auth.require_2fa_code
    def close_all():
        bot = account_bot(control=True)
        payload = request.get_json(silent=True) or {}
        reason = str(payload.get("reason", "Close all via dashboard"))[:120]
        # Mesmo método usado pelo /closeall do Telegram.
        try:
            left = bot._close_all_positions_daily_target(reason)
        except Exception as exc:
            logger.exception("Falha no close_all via dashboard")
            return jsonify({"ok": False, "error": str(exc)}), 500
        logger.warning(f"🚨 close_all via dashboard: {reason}")
        if left:
            return jsonify({"ok": False, "error": left}), 502
        return jsonify({"ok": True, "reason": reason})

    @app.route("/api/control/drain", methods=["POST"])
    @login_required
    def drain():
        """Drenar/Manter um par do martingale pelo painel (mesmo efeito do /drain do Telegram): JSON {symbol, on}.
        Persiste na hora em `martingale_drain_pairs` do bot_state; só o dono da conta e com CSRF (POST JSON do painel).
        Conta com worker: comando no control.json, aplicado e validado pelo worker (ack)."""
        bot = account_bot(control=True)
        payload = request.get_json(silent=True) or {}
        symbol = str(payload.get("symbol") or "").upper()
        on = bool(payload.get("on"))
        try:
            if isinstance(bot, accounts.WorkerAccount):
                if symbol not in bot.martingale_legs and (on or symbol not in bot.swapping):   # nem enfileira: o worker recusaria
                    raise ValueError("símbolo não é um par ativo do martingale")
                draining = bot.drain_pair(symbol, on)
            else:
                draining = set_pair_drain(bot, symbol, on, "dashboard")
        except LookupError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 409
        except TimeoutError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 504
        except (ValueError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "symbol": symbol, "on": on, "draining": draining})

    @app.route("/api/control/swap", methods=["POST"])
    @login_required
    def swap():
        """Trocar um par do martingale por uma moeda escolhida: JSON {symbol, to}. É o Drenar com destino: `to` ("ETH" ou
        "ETHUSDT") entra na vaga quando `symbol` fechar. Desfaz-se em /api/control/drain com on=false (Manter / Cancelar troca).
        Mesmas regras de acesso, erros e caminho do worker do Drenar; quem valida a moeda é o robô da conta."""
        bot = account_bot(control=True)
        payload = request.get_json(silent=True) or {}
        symbol, to = (str(payload.get(k) or "").strip().upper() for k in ("symbol", "to"))
        to = to if to.endswith("USDT") else f"{to}USDT"
        try:
            if to == "USDT":
                raise ValueError("escolha a moeda que vai entrar no lugar")
            if isinstance(bot, accounts.WorkerAccount):
                if symbol not in bot.martingale_legs and symbol not in bot.swapping:
                    raise ValueError("símbolo não é um par ativo do martingale")
                draining = bot.swap_pair(symbol, to)
            else:
                draining = set_pair_swap(bot, symbol, to, "dashboard")
        except LookupError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 409
        except TimeoutError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 504
        except (ValueError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "symbol": symbol, "to": to, "draining": draining})

    @app.route("/api/positions/<symbol>/close", methods=["POST"])
    @login_required
    @auth.require_2fa_code
    def close_position(symbol: str):
        bot = account_bot(control=True)
        payload = request.get_json(silent=True) or {}
        if payload.get("confirm") != symbol:
            return jsonify({"ok": False, "error": "confirm precisa ser igual ao símbolo"}), 400
        side = payload.get("side") or request.args.get("side") or None
        if side not in (None, "LONG", "SHORT"):
            return jsonify({"ok": False, "error": "side precisa ser LONG ou SHORT"}), 400
        # Mesmo caminho do exit do Donchian: fecha a mercado, registra, cancela o stop órfão.
        try:
            closed = bot.close_position_manual(symbol, "Manual (dashboard)", side=side)
        except LookupError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404
        except Exception as exc:
            logger.exception(f"Falha no fechamento manual de {symbol} via dashboard")
            return jsonify({"ok": False, "error": str(exc)}), 500
        if not closed:
            return jsonify({"ok": False, "error": "a exchange não confirmou o fechamento"}), 502
        return jsonify({"ok": True, "symbol": symbol, "note": closed if isinstance(closed, str) else "",
                        "server_time": datetime.now(timezone.utc).isoformat()})


# ----------------------------------------------------------------------
# Socket.IO event handlers
# ----------------------------------------------------------------------

def broadcast(app: Flask, socketio: SocketIO, event: str, payload: dict) -> None:
    """Manda o evento a cada socket cuja sessão ainda vale; os demais são desconectados."""
    for socket_id, sid in list(app.config["SOCKETS"].items()):
        if app.config["PLATFORM"].session_alive(sid):
            socketio.emit(event, payload, to=socket_id)
        else:
            socketio.server.disconnect(socket_id)


def _register_sockets(socketio: SocketIO) -> None:

    @socketio.on("connect")
    def on_connect():
        # Sem sessão o handshake é recusado (o cookie da sessão vem no polling do socket.io).
        # Os eventos do socket são do bot deste processo (broadcast): só quem é dono da conta dele conecta;
        # os demais usuários ficam no polling HTTP, que resolve a conta deles.
        from flask import current_app
        if not auth.has_session():
            return False
        mine = {a["id"] for a in current_app.config["PLATFORM"].accounts_for(auth.current_user()["id"])}
        if not mine & set(current_app.config["BOTS"]):
            return False
        current_app.config["SOCKETS"][request.sid] = session.get(auth.SID_KEY)
        # No connect, envia o estado vivo só pra quem conectou; o histórico o client pede por HTTP. Broadcast
        # (socketio.emit) aqui não chega: desde o python-socketio 5.19.1 o servidor não manda broadcast a um
        # cliente antes de o connect dele terminar.
        bot = current_app.config["BOT"]
        emit("snapshot", current_app.config["LIVE_PAYLOAD"](bot))

    @socketio.on("disconnect")
    def on_disconnect(*_):
        from flask import current_app
        current_app.config["SOCKETS"].pop(request.sid, None)

    @socketio.on("request_snapshot")
    def on_request_snapshot():
        # resposta só pra quem pediu (antes ia em broadcast pra todos os painéis abertos)
        from flask import current_app
        if not auth.has_session():   # a sessão que abriu o socket acabou depois do connect
            disconnect()
            return
        bot = current_app.config["BOT"]
        emit("snapshot", current_app.config["LIVE_PAYLOAD"](bot))
