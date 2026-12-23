"""run-migrations init container 的進入點：升級資料庫；資料庫已比這張映像新時，依環境決定略過或失敗。

正式區回退只換映像，資料庫留在較新的 schema。舊映像沒有新的 revision，直接跑 `alembic upgrade heads` 會以
`Can't locate revision` 失敗，後端起不來。正式區設 MIGRATIONS_ALLOW_NEWER_DATABASE=true：不升級、照常啟動。
會不會跨過舊程式讀不了的 schema，由建回退 tag 之前的 ci/release/migration_gate.py 判斷（docs/decisions.md D40）。

其他環境不設，照樣失敗：那裡沒有回退，映像缺少資料庫的 revision 代表 migration 檔被刪掉或改名，要當場看到。
"""

import os
import sys

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, pool

# 映像裡的同步驅動是 psycopg 3，SQLAlchemy 對 postgresql:// 預設找 psycopg2。
url = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
with create_engine(url, poolclass=pool.NullPool).connect() as connection:
    applied = set(MigrationContext.configure(connection).get_current_heads())
known = {script.revision for script in ScriptDirectory.from_config(Config("alembic.ini")).walk_revisions()}

if newer := sorted(applied - known):
    if os.environ.get("MIGRATIONS_ALLOW_NEWER_DATABASE") == "true":
        print(f"資料庫的 revision {newer} 不在這張映像裡：視為回退後的較新資料庫，不升級。", flush=True)
        sys.exit(0)
    sys.exit(f"資料庫的 revision {newer} 不在這張映像裡：migration 檔被刪掉或改名，或映像比資料庫舊。")

os.execvp("alembic", ["alembic", "upgrade", "heads"])
