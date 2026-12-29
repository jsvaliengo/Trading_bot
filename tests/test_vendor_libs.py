"""Bibliotecas JS do painel servidas pelo próprio Orbe (static/vendor), sem CDN: o painel opera dinheiro real."""
import hashlib
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "trading_bot" / "web"
VENDOR = WEB / "static" / "vendor"

# sha256 do arquivo dentro do pacote oficial do npm (chart.js, lightweight-charts, socket.io-client)
LIBS = {
    "chart.js-4.4.1.umd.js": "74401d738dd3e03ee5dfb3b6841210fe2c4ead8a960c4011ca4ba0b78a9fd8f3",
    "lightweight-charts-4.2.3.standalone.production.js": "c7dda807d662a95b3d257119ed315cec669e3bdf5aaece75c480a39307f23540",
    "socket.io-4.7.5.min.js": "73eba16bc895fdfa454e27ecb80def31ede8d861f99e175ff93b110eabec044f",
}
EXTERNAL_TAG = re.compile(r"""<(?:script|link)\b[^>]*?\b(?:src|href)\s*=\s*["']?\s*(?:https?:)?//[^>]*>""", re.I)
EXTERNAL_CSS = re.compile(r"""(?:@import\s+|url\(\s*)["']?\s*(?:https?:)?//[^\s;)]*""", re.I)


def test_no_script_or_style_from_another_domain():
    assert EXTERNAL_TAG.search('<script defer src="https://unpkg.com/x.js">') and EXTERNAL_TAG.search("<link rel=stylesheet href=//cdn.x/y.css>")
    assert EXTERNAL_CSS.search("@import 'https://x/y.css'") and EXTERNAL_CSS.search("url(//x/y.woff2)")
    found = []
    for f in [*WEB.glob("templates/**/*.html"), *WEB.glob("static/css/**/*.css")]:
        text = f.read_text(encoding="utf-8")
        found += [(f.name, m) for rx in (EXTERNAL_TAG, EXTERNAL_CSS) for m in rx.findall(text)]
    assert found == []


def test_vendor_files_match_registered_hash_and_are_loaded_before_the_app():
    assert {f.name for f in VENDOR.glob("*.js")} == set(LIBS)
    html = (WEB / "templates" / "dashboard.html").read_text(encoding="utf-8")
    for name, sha in LIBS.items():
        assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == sha, name
        assert (VENDOR / f"{re.split(r'-[0-9]', name)[0]}-LICENSE.txt").is_file(), name
        assert 0 < html.find(f"static_url('vendor/{name}')") < html.index("static_url('js/main.js')"), name
