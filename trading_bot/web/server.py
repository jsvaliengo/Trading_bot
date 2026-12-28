"""
DashboardServer — thread runner que sobe o Flask + SocketIO em background
e expõe métodos para o bot empurrar eventos em tempo real.

Lifecycle:
    server = DashboardServer(bot)
    server.start()                    # spawn thread (no-op se ENABLED=False)
    server.emit_position_opened(...)  # chamado pelo ExecutionEngine
    server.emit_position_closed(...)
    server.emit_regime_changed(...)
    server.stop()                     # join thread no shutdown
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, Optional

from ..core.config import config

logger = logging.getLogger(__name__)


class DashboardServer:
    """Wraps Flask+SocketIO numa thread daemon ligada a uma instância do bot."""

    def __init__(self, bot):
        self._bot = bot
        self._app = None
        self._socketio = None
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(getattr(config, "DASHBOARD_ENABLED", False))

    def start(self) -> bool:
        """Sobe o Flask numa thread daemon. Retorna True se iniciou, False se skipped."""
        with self._lock:
            if self._started:
                return True
            if not self.enabled:
                logger.info("📊 Dashboard desabilitado (DASHBOARD_ENABLED=False) — pulando")
                return False

            try:
                from .app import create_app
                self._app, self._socketio = create_app(self._bot)
            except RuntimeError as exc:
                # Credenciais ausentes — bot continua sem dashboard.
                logger.error(f"📊 Dashboard NÃO SUBIU: {exc}")
                return False
            except Exception:
                logger.exception("📊 Falha inesperada ao criar Flask app — dashboard desabilitado")
                return False

            host = str(getattr(config, "DASHBOARD_HOST", "127.0.0.1"))
            port = int(getattr(config, "DASHBOARD_PORT", 5050))

            def _run():
                # O Flask imprime um banner de startup via click.echo
                # (flask.cli.show_server_banner). Num processo sem stdout
                # utilizável — ex.: respawn do bot sob screen/pipe — o click.echo
                # levanta e derruba o servidor ANTES de começar a servir. Como o
                # banner é irrelevante para um servidor em thread daemon,
                # silenciamos para o dashboard sobreviver a qualquer contexto de
                # stdout.
                try:
                    import flask.cli
                    flask.cli.show_server_banner = lambda *args, **kwargs: None
                except Exception:
                    pass
                try:
                    self._socketio.run(
                        self._app,
                        host=host,
                        port=port,
                        debug=False,
                        use_reloader=False,
                        allow_unsafe_werkzeug=True,
                    )
                except Exception:
                    logger.exception("📊 Dashboard server crashed")

            self._thread = threading.Thread(target=_run, name="dashboard-server", daemon=True)
            self._thread.start()
            from .credits import start_daemon
            start_daemon(self._app.config["PLATFORM"], asaas_client=self._app.config.get("ASAAS_CLIENT"))   # trava de crédito + PIX pendentes
            if bool(getattr(config, "ASSISTANT_ENABLED", False)):
                from ..ai.daily_report import start_daemon as start_report_daemon
                from .assistant_routes import report_provider
                app = self._app

                def _factory():
                    with app.app_context():   # report_provider lê current_app (provider injetado nos testes)
                        return report_provider()
                start_report_daemon(app, _factory)   # resumo de ontem pronto antes do 1º acesso ao painel
            from . import api_usage
            api_usage.start_daemon(self._app.config["PLATFORM"])   # avisa o admin antes do limite de consultas da Bitget
            from . import webpush
            if webpush.enabled():
                webpush.start_daemon(self._app)   # notificação do navegador a cada trade fechado
            if bool(getattr(config, "WORKER_SUPERVISOR_ENABLED", True)):
                from . import worker_supervisor
                worker_supervisor.start_daemon(self._app)   # liga/desliga o screen bot-accN conforme worker.enabled
            if bool(getattr(config, "INCOME_LEDGER_ENABLED", True)):
                from . import income_ledger
                income_ledger.start_daemon(self._app)   # guarda extrato da corretora + PTAX (base do relatório do IR)
            self._started = True
            logger.info(f"📊 Dashboard ativo em http://{host}:{port}/ (login obrigatório)")
            return True

    def stop(self) -> None:
        """No-op gracioso. Como a thread é daemon, encerra junto com o processo."""
        # Flask-SocketIO em modo threading não expõe shutdown limpo sem
        # eventlet/gevent. Para o uso real (thread daemon do bot), o sistema
        # operacional encerra junto. Mantido como hook futuro.
        return

    # ------------------------------------------------------------------
    # Hooks para o bot empurrar eventos em tempo real
    # ------------------------------------------------------------------

    def _emit(self, event: str, payload: Dict[str, Any]) -> None:
        if not self._started or self._socketio is None:
            return
        try:
            from .app import broadcast
            broadcast(self._app, self._socketio, event, payload)
        except Exception:
            # Falha de WebSocket não pode derrubar o trading.
            logger.exception(f"📊 Falha ao emitir {event} no SocketIO")

    def emit_position_opened(self, payload: Dict[str, Any]) -> None:
        self._emit("position_opened", payload)

    def emit_position_closed(self, payload: Dict[str, Any]) -> None:
        self._emit("position_closed", payload)

    def emit_regime_changed(self, payload: Dict[str, Any]) -> None:
        self._emit("regime_changed", payload)

    def emit_balance_update(self, payload: Dict[str, Any]) -> None:
        self._emit("balance_update", payload)
