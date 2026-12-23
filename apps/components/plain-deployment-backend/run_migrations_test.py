# /// script
# requires-python = ">=3.12"
# dependencies = ["alembic==1.20.1"]
# ///
"""run_migrations.py 的迴歸測試：真的 alembic、SQLite、兩個版本的 migration 目錄（新版多一支）。

執行：`uv run apps/components/plain-deployment-backend/run_migrations_test.py`（CI 用 pipx run）。
"""

import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).with_name("run_migrations.py")
ALEMBIC = [sys.executable, "-m", "alembic", "upgrade", "heads"]
ENV_PY = """
import os
from alembic import context
from sqlalchemy import create_engine
with create_engine(os.environ["DATABASE_URL"]).connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
"""


def image(root: Path, name: str, *revisions: tuple[str, str | None, str]) -> Path:
    """一張映像的 /app：alembic.ini 與 alembic/versions。"""
    versions = root / name / "alembic" / "versions"
    versions.mkdir(parents=True)
    (root / name / "alembic.ini").write_text("[alembic]\nscript_location = alembic\npath_separator = os\n")
    (versions.parent / "env.py").write_text(ENV_PY)
    for revision, down, sql in revisions:
        (versions / f"{revision}.py").write_text(
            f"from alembic import op\nrevision = {revision!r}\ndown_revision = {down!r}\n"
            f"def upgrade():\n    op.execute({sql!r})\n"
        )
    return root / name


def main() -> None:
    first = ("r1", None, "CREATE TABLE a (id INTEGER)")
    second = ("r2", "r1", "CREATE TABLE b (id INTEGER)")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old, new = image(root, "old", first), image(root, "new", first, second)
        broken = image(root, "broken", first, ("r2", "r1", "CREATE TABEL b"))
        # run_migrations.py 以 PATH 找 alembic，與映像相同
        bin_dir = root / "bin"
        bin_dir.mkdir()
        (bin_dir / "alembic").write_text(f'#!/bin/sh\nexec "{sys.executable}" -m alembic "$@"\n')
        (bin_dir / "alembic").chmod(0o755)

        def run(app: Path, db: str, command: list[str] | None = None, **env: str) -> tuple[int, str]:
            done = subprocess.run(
                command or [sys.executable, str(SCRIPT)],
                cwd=app,
                env={
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "PYTHONUTF8": "1",
                    "DATABASE_URL": f"sqlite:///{root / db}",
                    **env,
                },
                capture_output=True,
                text=True,
                check=False,
            )
            return done.returncode, done.stdout + done.stderr

        def state(db: str) -> tuple[list[str], list[str]]:
            with sqlite3.connect(root / db) as connection:
                tables = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1")]
                heads = [r[0] for r in connection.execute("SELECT version_num FROM alembic_version")]
            return heads, [t for t in tables if t != "alembic_version"]

        allow = {"MIGRATIONS_ALLOW_NEWER_DATABASE": "true"}
        for db, env in (("staging.db", {}), ("prod.db", allow)):
            code, out = run(old, db, **env)
            assert code == 0 and state(db) == (["r1"], ["a"]), f"空資料庫要升到 head：{out}"
            code, out = run(new, db, **env)
            assert code == 0 and state(db) == (["r2"], ["a", "b"]), f"有新的 migration 要套用：{out}"
            code, out = run(new, db, **env)
            assert code == 0, f"已在 head 要能重跑：{out}"

        code, out = run(old, "prod.db", ALEMBIC)
        assert code != 0 and "Can't locate revision identified by 'r2'" in out, f"這個測試要重現的失敗不見了：{out}"
        code, out = run(old, "prod.db", **allow)
        assert code == 0 and state("prod.db") == (["r2"], ["a", "b"]), f"回退後舊映像要能啟動，且不動資料庫：{out}"
        code, out = run(old, "staging.db")
        assert code != 0 and "r2" in out, f"沒有允許的環境要失敗：{out}"
        code, out = run(new, "prod.db", **allow)
        assert code == 0, f"回退後再晉升要照常：{out}"

        run(old, "broken.db", **allow)
        code, out = run(broken, "broken.db", **allow)
        assert code != 0 and state("broken.db")[0] == ["r1"], f"migration 本身失敗不能被當成資料庫較新：{out}"
    print("[run_migrations] test OK")


if __name__ == "__main__":
    main()
