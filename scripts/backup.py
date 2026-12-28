#!/usr/bin/env python3
"""
Backup diário do runtime/ do Orbe e restauração em pasta nova (docs/BACKUP.md).

  python3 scripts/backup.py                             # cria o pacote (cron)
  python3 scripts/backup.py --restore PACOTE PASTA_NOVA # restaura; recusa pasta que já tenha algo

Só biblioteca padrão, como o heartbeat.py: funciona com o venv ou o código do bot quebrados.
Entra só o que está em PATTERNS. O .env fica de fora de propósito: o segredo que decifra as chaves da
corretora não pode viajar junto com o banco. Qualquer falha sai com código 1 e "FALHOU" no log, sem
apagar nenhum pacote antigo.
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATTERNS = (
    "platform.db", "trades.*.db", "bot_state.*.json", "push_cursor.json", "missing_symbols.json",
    "accounts/*/trades.*.db", "accounts/*/bot_state.*.json", "accounts/*/control.json",
    "accounts/*/missing_symbols.json", "accounts/*/worker.enabled",
)
NAME_RE = re.compile(r"orbe-backup-(\d{8}-\d{6})\.tar\.gz")
KEEP_DAYS, KEEP_WEEKS = 7, 4
LOCK_TIMEOUT_S = 60.0


def copy_db(src: Path, dst: Path) -> None:
    """Cópia consistente pela API de backup do SQLite (inclui o que ainda está no -wal)."""
    deadline = time.monotonic() + LOCK_TIMEOUT_S

    def guard(*_: int) -> None:   # sem isto o backup() espera um banco travado para sempre
        if time.monotonic() > deadline:
            raise TimeoutError(f"{src}: banco ocupado por mais de {LOCK_TIMEOUT_S:.0f}s")

    with closing(sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)) as source, \
            closing(sqlite3.connect(dst)) as target:
        source.backup(target, progress=guard)


def check(folder: Path) -> None:
    """Levanta se algum banco ou JSON da pasta estiver corrompido."""
    for path in folder.rglob("*"):
        if path.suffix == ".db":
            with closing(sqlite3.connect(path)) as conn:
                result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise ValueError(f"{path.name}: integrity_check = {result}")
        elif path.suffix == ".json":
            json.loads(path.read_text(encoding="utf-8"))


def restore(archive: Path, dest: Path) -> None:
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise FileExistsError(f"{dest} já existe e não está vazia: escolha uma pasta nova")
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(dest, filter="data")
    check(dest)
    # Ordem pendente (fechar posição, retomar) valia no dia do backup: não pode ser executada de novo.
    for path in dest.glob("accounts/*/control.json"):
        control = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({k: v for k, v in control.items() if k not in ("commands", "paused")}), encoding="utf-8")


def backup(runtime: Path, dest: Path) -> Path:
    if not (runtime / "platform.db").is_file():
        raise FileNotFoundError(f"{runtime / 'platform.db'} não existe")
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest.chmod(0o700)
    final = dest / f"orbe-backup-{datetime.now():%Y%m%d-%H%M%S}.tar.gz"
    with tempfile.TemporaryDirectory(prefix=".tmp-", dir=dest) as tmp:
        stage, part = Path(tmp, "stage"), Path(tmp, "pacote.tar.gz")
        for src in sorted(p for pattern in PATTERNS for p in runtime.glob(pattern)):
            dst = stage / src.relative_to(runtime)
            dst.parent.mkdir(parents=True, exist_ok=True)
            (copy_db if src.suffix == ".db" else shutil.copyfile)(src, dst)
        with tarfile.open(part, "w:gz") as tar:
            tar.add(stage, arcname=".")
        restore(part, Path(tmp, "prova"))   # só vira backup o pacote que restaura
        with part.open("rb") as f:
            os.fsync(f.fileno())
        os.replace(part, final)
    return final


def prune(dest: Path) -> list[Path]:
    """Mantém os pacotes dos 7 dias mais recentes e o último de cada uma das 4 semanas mais recentes."""
    dated = {}
    for path in dest.iterdir():
        match = NAME_RE.fullmatch(path.name)
        if match and path.is_file() and not path.is_symlink():
            dated[path] = datetime.strptime(match[1], "%Y%m%d-%H%M%S")
    days = sorted({d.date() for d in dated.values()})[-KEEP_DAYS:]
    weeks = {d.isocalendar()[:2]: path for path, d in sorted(dated.items(), key=lambda item: item[1])}
    keep = {p for p, d in dated.items() if d.date() in days} | {weeks[w] for w in sorted(weeks)[-KEEP_WEEKS:]}
    removed = sorted(set(dated) - keep)
    for path in removed:
        path.unlink()
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Backup e restauração do runtime/ do Orbe")
    parser.add_argument("--runtime", type=Path, default=ROOT / "runtime")
    parser.add_argument("--dest", type=Path, default=Path.home() / "orbe_backups")
    parser.add_argument("--restore", nargs=2, type=Path, metavar=("PACOTE", "PASTA_NOVA"))
    args = parser.parse_args()
    os.umask(0o077)
    started = time.monotonic()
    try:
        if args.restore:
            restore(*args.restore)
            done = f"restaurado em {args.restore[1]}"
        else:
            final = backup(args.runtime, args.dest)
            removed = prune(args.dest)
            done = f"{final} {final.stat().st_size / 1024:.0f} KB, {len(removed)} antigo(s) apagado(s)"
    except Exception as exc:  # noqa: BLE001
        print(f"{datetime.now():%Y-%m-%d %H:%M:%S} backup: FALHOU {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} backup: OK {done} ({time.monotonic() - started:.1f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
