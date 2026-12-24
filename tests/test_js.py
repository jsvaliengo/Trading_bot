"""Roda os testes de tests/js (node, sem dependências) junto com o pytest, para o CI barrar regressão do main.js."""
import shutil
import subprocess
from pathlib import Path

import pytest

JS = sorted((Path(__file__).parent / "js").glob("test_*.js"))


@pytest.mark.skipif(shutil.which("node") is None, reason="node não instalado")
@pytest.mark.parametrize("path", JS, ids=lambda p: p.stem)
def test_js(path):
    out = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-3000:]
