"""Layout do painel por usuário (Mesa | Órbita): coluna no PlatformStore, POST /api/me/layout e render no servidor."""

from __future__ import annotations

import os
import re
import sqlite3

import pytest
from werkzeug.security import generate_password_hash

from test_dashboard import _csrf, _dashboard_config, _login, _make_bot, _post  # noqa: F401  (fixture autouse + helpers)


def test_layout_column_migrates_idempotently_with_orbita_default(tmp_path):
    """Banco antigo (sem a coluna) ganha `layout` = orbita no boot; valor fora de mesa|orbita é recusado no store."""
    from trading_bot.web.platform import PlatformStore
    db = tmp_path / "p.db"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,"
                      " display_name TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);")
    con.execute("INSERT INTO users VALUES (1, 'admin', ?, 'admin', '2026-01-01')", (generate_password_hash("secret"),))
    con.commit()
    con.close()
    store = PlatformStore(str(db), secret="s")
    assert store.user(1)["layout"] == "orbita"
    store.set_layout(1, "mesa")
    with pytest.raises(ValueError):
        store.set_layout(1, "<script>")
    assert PlatformStore(str(db), secret="s").user(1)["layout"] == "mesa"   # 2º boot: migração não apaga a escolha


def test_new_user_gets_orbita_even_when_column_default_is_mesa(tmp_path):
    """Banco de antes da troca do padrão tem DEFAULT 'mesa' na coluna: usuário novo nasce na Órbita e quem já está em Mesa fica."""
    from trading_bot.web import platform
    db = tmp_path / "p.db"
    con = sqlite3.connect(db)
    con.executescript(platform.SCHEMA.replace("DEFAULT 'orbita'", "DEFAULT 'mesa'"))
    con.execute("INSERT INTO users (username, password_hash, created_at) VALUES ('admin', 'x', '2026-01-01')")
    con.commit()
    con.close()
    store = platform.PlatformStore(str(db), secret="s")
    assert store.user(1)["layout"] == "mesa"
    assert store.user(store.create_user("maria", "senha-forte"))["layout"] == "orbita"


def test_layout_api_validates_value_csrf_and_is_per_user():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    store = app.config["PLATFORM"]
    store.create_user("maria", "senha-forte")
    admin, maria = app.test_client(), app.test_client()
    _login(admin)
    _login(maria, user="maria", pw="senha-forte")
    admin.get("/")
    assert admin.post("/api/me/layout", json={"layout": "orbita"}).status_code == 400   # sem X-CSRF-Token
    assert admin.post("/api/me/layout", json={"layout": "orbita"}, headers={"X-CSRF-Token": "errado"}).status_code == 400
    assert _post(admin, "/api/me/layout", {"layout": "neon"}).status_code == 400
    assert _post(admin, "/api/me/layout", {}).status_code == 400
    assert _post(admin, "/api/me/layout", {"layout": ["orbita"]}).status_code == 400
    anon = app.test_client()
    anon.get("/login")
    assert anon.post("/api/me/layout", json={"layout": "orbita"}, headers={"X-CSRF-Token": _csrf(anon)}).status_code == 401
    assert store.user(1)["layout"] == "orbita"
    # usuário comum (cliente) escolhe para si e não mexe no de outro
    r = _post(maria, "/api/me/layout", {"layout": "mesa"})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "layout": "mesa"}
    cookie = r.headers["Set-Cookie"]
    assert "orbe-layout=mesa" in cookie and "SameSite=Lax" in cookie
    assert store.user_by_name("maria")["layout"] == "mesa" and store.user(1)["layout"] == "orbita"
    assert _post(maria, "/api/me/layout", {"layout": "orbita"}).status_code == 200
    assert store.user_by_name("maria")["layout"] == "orbita"


def test_dashboard_renders_each_layout_server_side():
    """O servidor marca <html data-layout> e escolhe a folha de estilo; fontes da Órbita só nela; seletor no menu do perfil."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    assert 'data-layout="orbita"' in client.get("/").data.decode()   # nunca escolheu: Órbita
    store = app.config["PLATFORM"]
    store._conn.execute("UPDATE users SET layout = 'neon' WHERE id = 1")
    store._conn.commit()
    assert 'data-layout="orbita"' in client.get("/").data.decode()   # valor inválido no banco: Órbita
    assert _post(client, "/api/me/layout", {"layout": "mesa"}).status_code == 200
    html = client.get("/").data.decode()
    assert '<html lang="pt-BR" data-layout="mesa">' in html and "css/mesa.css" in html and "css/orbita.css" not in html
    assert "Unbounded" not in html and 'class="orb-hero"' not in html and ">Modo defensivo<" in html and ">Retomar<" in html
    assert re.search(r'aria-checked="true" data-layout-set="mesa"', html) and 'data-layout-set="orbita"' in html
    assert _post(client, "/api/me/layout", {"layout": "orbita"}).status_code == 200
    html = client.get("/").data.decode()
    assert '<html lang="pt-BR" data-layout="orbita">' in html and "css/orbita.css" in html and "css/mesa.css" not in html
    assert "fonts/Unbounded-Variable.woff2" in html and "fonts/HankenGrotesk-Variable.woff2" in html
    assert ">Retomar<" in html and ">Funcionando<" not in html   # o main.js (renderCtlSeg) troca o rótulo só com o robô rodando
    assert re.search(r'aria-checked="true" data-layout-set="orbita"', html)
    # um só main.js: os mesmos ids existem uma vez em cada layout (a Saúde da banca vira o anel do herói, sem duplicar)
    for el in ("gauge-card", "gauge-arc", "gauge-v", "gauge-legend", "ctl-pause", "ctl-resume", "ctl-defensive", "ctl-close",
               "btn-pause", "btn-resume", "btn-close-all", "mg-list", "legs-flag", "hold-table", "sum-card", "risk-card", "tact-card",
               "act-list", "kpi-risk", "kpi-equity"):
        assert html.count(f'id="{el}"') == 1, el
    assert 'class="orb-hero"' in html and 'data-legs-mode="compact"' in html and 'data-legs-mode="detailed"' in html


def test_login_page_follows_layout_cookie():
    """Antes de autenticar não há usuário: o cookie não sensível do último layout escolhe a folha; valor estranho cai na Órbita."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    assert "css/orbita.css" in client.get("/login").data.decode()
    client.set_cookie("orbe-layout", "mesa")
    assert "css/mesa.css" in client.get("/login").data.decode()
    client.set_cookie("orbe-layout", "x\"><script>")
    page = client.get("/login").data.decode()
    assert "css/orbita.css" in page and '"><script>' not in page and page.count("<script>") == 1   # só o da casca de celular


def test_orbita_assets_exist_with_license():
    base = "trading_bot/web/static"
    for f in ("css/orbita.css", "fonts/Unbounded-Variable.woff2", "fonts/HankenGrotesk-Variable.woff2", "fonts/Orbita-OFL.txt"):
        assert os.path.getsize(os.path.join(base, f)) > 1000, f
    lic = open(os.path.join(base, "fonts/Orbita-OFL.txt"), encoding="utf-8").read()
    assert "SIL Open Font License" in lic and "Unbounded" in lic and "Hanken Grotesk" in lic


def test_mobile_login_never_reveals_user_and_disables_blocked_button():
    """O login do celular (mesma página) mostra o mesmo erro para usuário que existe ou não; bloqueado, o botão leva o tempo de espera."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    page = client.get("/login").data.decode()
    assert "data-blocked" not in page and 'id="help-open"' in page
    token = page.split('name="csrf" value="')[1].split('"')[0]
    posts = [client.post("/login", data={"username": u, "password": "errada", "csrf": token}) for u in ("admin", "ninguem")]
    strip = [r.data.decode().replace("ninguem", "admin") for r in posts]
    assert strip[0] == strip[1] and "inválidos" in strip[0]
    for _ in range(6):
        last = client.post("/login", data={"username": "admin", "password": "errada", "csrf": token})
    assert last.status_code == 429 and 'data-blocked="15"' in last.data.decode()


def test_pix_fee_estimate_matches_the_terms():
    """A estimativa líquida do celular usa a tarifa de asaas.py, que é a dos Termos; o crédito de verdade usa o netValue da API."""
    from trading_bot.web import asaas
    with open("docs/TERMOS.md", encoding="utf-8") as f:
        assert f"R$ {asaas.PIX_FEE_BRL:.2f} por PIX recebido".replace(".", ",") in f.read()
