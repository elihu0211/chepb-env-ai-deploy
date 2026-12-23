#!/usr/bin/env python3
"""回退與晉升時，比對 backend 映像的 migration 與正式區資料庫已套用的（docs/decisions.md D40）。

回退只退映像與清單，資料庫留在較新的 schema。舊映像沒有新的 revision，`alembic upgrade heads` 會以
`Can't locate revision` 失敗，後端起不來、其餘工作負載卻已換成舊版。所以建回退 tag 之前先判斷：

- 沒有跨過 migration：放行。
- 跨過的都只新增（expand）：目標版本的 run-migrations 認得這種情況（正式區 overlay 設了 TOLERANT_ENV）就放行，
  舊程式直接跑在較新的 schema 上；早於它的版本起不來，擋下。
- 跨過破壞性 migration（檔內有 BREAKING_MARKER）：擋下，要先由人 `alembic downgrade`，再以 --db-revision 告知。

CI 沒有叢集存取，讀不到資料庫的 alembic_version。「已套用」以最近一次晉升（patch 0 的 tag）起所有 tag 的 backend
映像推定：晉升一律從 main 來，promote 子命令又保證新映像涵蓋已套用的 revision，所以這個聯集就是全部。

revision 清單讀自映像裡 `COPY … /app/alembic` 那一層，不是契約 label：label 沒有這份清單，已發布的映像也補不了，
而要回去的正是已發布的映像。讀不到就失敗，不放行。

用法（stdin 是 `git ls-remote --tags origin 'refs/tags/prod/v*'` 的輸出；在倉庫內執行，需要 GHCR_TOKEN）：
  migration_gate.py rollback <目標 tag> [--db-revision <revision>]
      放行：stdout 印一行摘要，exit 0。擋下：stderr 印原因與下一步，exit 4。
      --db-revision：已由人 downgrade 時，資料庫現在的 revision；只檢查目標映像認得它。
  migration_gate.py promote
      工作樹 prod overlay 引用的 backend 映像必須包含已套用的 revision，否則 exit 4：正式區的 run-migrations 會把
      不認得的 revision 當成「資料庫較新」而略過升級，缺了 revision 的映像會讓後面的 migration 無聲漏跑。
  migration_gate.py --selftest
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import _app_contract
import _registry
import prod_tags

BLOCKED = 4
ALEMBIC_DIR = "/app/alembic"
PROD_OVERLAY = "apps/overlays/prod"
# 正式區 overlay 設給 run-migrations 的環境變數（apps/components/plain-deployment-backend/run_migrations.py）。
TOLERANT_ENV = "MIGRATIONS_ALLOW_NEWER_DATABASE"
# 程式碼庫 check-migration-expand-contract.py 的豁免標記：檔內有它，代表這支 migration 含破壞性變更。
BREAKING_MARKER = "expand-contract-exempt:"
DOC = "docs/promote-prod.md「回退跨過 migration」"

_REVISION = re.compile(r"""^revision[^=\n]*=\s*["']([^"']+)["']""", re.MULTILINE)
_DOWN_REVISION = re.compile(r"^down_revision[^=\n]*=\s*(\([^)]*\)|\[[^\]]*\]|[^\n]*)", re.MULTILINE)
_QUOTED = re.compile(r"""["']([^"']+)["']""")


class Migration(NamedTuple):
    parents: tuple[str, ...]
    breaking: bool


Migrations = dict[str, Migration]


def parse(files: dict[str, bytes], where: str) -> Migrations:
    """`versions/*.py` → revision 與它的上一版、是否破壞性。"""
    out: Migrations = {}
    for path, raw in files.items():
        if "/versions/" not in path or not path.endswith(".py") or path.endswith("/__init__.py"):
            continue
        text = raw.decode("utf-8")
        revision, down = _REVISION.findall(text), _DOWN_REVISION.findall(text)
        if len(revision) != 1 or len(down) != 1:
            raise _registry.RegistryError(f"{where} 的 {path} 讀不出 revision 與 down_revision")
        out[revision[0]] = Migration(tuple(_QUOTED.findall(down[0])), BREAKING_MARKER in text)
    if not out:
        raise _registry.RegistryError(f"{where} 的 {ALEMBIC_DIR} 沒有任何 migration")
    return out


def describe(migrations: Migrations, revisions: Iterable[str]) -> str:
    return "、".join(f"{r}（破壞性）" if migrations[r].breaking else r for r in sorted(revisions))


def rollback_verdict(
    target: Migrations, applied: Migrations, tolerant: bool, db_revision: str | None = None
) -> tuple[bool, str]:
    """（可不可以回退, 摘要或擋下的原因與下一步）。"""
    if db_revision:
        if db_revision in target:
            return True, f"資料庫已由人降到 {db_revision}，目標映像認得它"
        return False, f"目標映像沒有 revision {db_revision}，後端仍會起不來。確認資料庫目前的 revision 後重跑。"
    crossed = applied.keys() - target.keys()
    if not crossed:
        return True, "沒有跨過 migration"
    breaking = {r for r in crossed if applied[r].breaking}
    if tolerant and not breaking:
        return True, f"跨過 {len(crossed)} 支只新增的 migration，資料庫維持較新的 schema：{describe(applied, crossed)}"
    why = (
        "其中有破壞性 migration，舊程式不一定讀得了現在的 schema"
        if breaking
        else "目標版本的 run-migrations 遇到較新的資料庫會失敗，後端起不來"
    )
    base = "、".join(sorted({p for r in crossed for p in applied[r].parents if p in target}))
    return False, (
        f"回退會跨過 {len(crossed)} 支 migration：{describe(applied, crossed)}。\n"
        f"{why}。沒有建 tag，正式區不變。\n"
        f"下一步：能往前修就晉升修正版；一定要回退，先由人把資料庫降到 {base}，"
        f"再以 db_revision={base} 重跑 rollback-prod（{DOC}）。"
    )


def promote_verdict(new: Migrations, applied: Migrations) -> tuple[bool, str]:
    if missing := applied.keys() - new.keys():
        return False, (
            f"要晉升的 backend 映像缺少正式區已套用的 revision：{describe(applied, missing)}。\n"
            "後面的 migration 會被略過而不報錯。先在程式碼庫補回這些 migration 檔（要撤銷就新增一支反向的），再晉升。"
        )
    added = new.keys() - applied.keys()
    if not added:
        return True, "這次晉升沒有新的 migration"
    note = "，含破壞性：退步時不會自動回退" if any(new[r].breaking for r in added) else ""
    return True, f"這次晉升帶 {len(added)} 支新的 migration{note}：{describe(new, added)}"


def release_line(tags: dict[prod_tags.Version, str]) -> list[prod_tags.Version]:
    """最近一次晉升（patch 0）起的所有 tag，含其後的回退與 hotfix。"""
    last = max((v for v in tags if v[2] == 0), default=prod_tags.current(tags))
    return sorted(v for v in tags if v >= last)


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def _backend_ref(tag: str) -> str:
    _git("fetch", "-q", "--depth=1", "origin", f"refs/tags/{tag}:refs/tags/{tag}")
    path = f"{PROD_OVERLAY}/kustomization.yaml"
    return _app_contract.image_ref_in(_git("show", f"{tag}^{{commit}}:{path}"), f"{tag} 的 {path}")


def _tolerant(*tree: str) -> bool:
    """正式區 overlay 有沒有設 TOLERANT_ENV；不給 tree 就看工作樹。"""
    found = subprocess.run(["git", "grep", "-q", "-F", TOLERANT_ENV, *tree, "--", PROD_OVERLAY], check=False).returncode
    if found not in (0, 1):
        raise RuntimeError(f"git grep 失敗（exit {found}）")
    return found == 0


def _load(refs: Iterable[str]) -> Migrations:
    out: Migrations = {}
    for ref in dict.fromkeys(refs):
        out |= parse(_registry.copied_files(ref, ALEMBIC_DIR), ref)
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="比對 backend 映像的 migration 與正式區已套用的")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rb = sub.add_parser("rollback")
    rb.add_argument("target")
    rb.add_argument("--db-revision")
    sub.add_parser("promote")
    args = ap.parse_args(argv)
    try:
        applied_refs = [_backend_ref(prod_tags.name(v)) for v in release_line(prod_tags.parse(sys.stdin.read()))]
        if args.cmd == "promote":
            ok, message = promote_verdict(_load([_app_contract.image_ref(PROD_OVERLAY)]), _load(applied_refs))
        else:
            target = _load([_backend_ref(args.target)])
            applied = {} if args.db_revision else _load(applied_refs)
            ok, message = rollback_verdict(target, applied, _tolerant(f"{args.target}^{{commit}}"), args.db_revision)
    except (_registry.RegistryError, _app_contract.ContractError) as exc:
        print(f"ERROR: 無法比對 migration，正式區不變：{exc}", file=sys.stderr)
        return 1
    print(message if ok else f"ERROR: {message}", file=sys.stdout if ok else sys.stderr)
    return 0 if ok else BLOCKED


def _selftest() -> int:
    def source(revision: str, down: str, extra: str = "") -> bytes:
        return f'"""說明\n\nRevises: 別當成欄位\n"""\n{extra}\nrevision: str = "{revision}"\ndown_revision: str | None = {down}\n'.encode()

    files = {
        "app/alembic/env.py": b"",
        "app/alembic/versions/__init__.py": b"",
        "app/alembic/versions/a_first.py": source("a", "None"),
        "app/alembic/versions/b_expand.py": source("b", '"a"'),
        "app/alembic/versions/c_merge.py": source("c", '(\n    "b",\n    "a",\n)'),
        "app/alembic/versions/d_contract.py": source("d", "'c'", "# expand-contract-exempt: 舊名已無讀寫"),
    }
    everything = parse(files, "x")
    assert everything == {
        "a": Migration((), False),
        "b": Migration(("a",), False),
        "c": Migration(("b", "a"), False),
        "d": Migration(("c",), True),
    }, everything
    for bad in ({}, {"app/alembic/versions/x.py": b"revision = '1'\n"}):
        try:
            parse(bad, "x")
        except _registry.RegistryError:
            continue
        raise AssertionError(f"{bad} 必須報錯，不能當成沒有 migration")

    def upto(*revisions: str) -> Migrations:
        return {r: everything[r] for r in revisions}

    ab, abc = upto("a", "b"), upto("a", "b", "c")
    assert rollback_verdict(abc, abc, tolerant=False)[0], "沒跨過 migration 一律放行，舊版本也一樣"
    assert rollback_verdict(everything, abc, tolerant=False)[0], "目標比較新不算跨過"
    ok, message = rollback_verdict(ab, abc, tolerant=True)
    assert ok and "c" in message, message
    # 2026-12-23 的情況：目標版本早於 run_migrations.py，只新增的也起不來。
    ok, message = rollback_verdict(ab, abc, tolerant=False)
    assert not ok and "db_revision=" in message, message
    ok, message = rollback_verdict(abc, everything, tolerant=True)
    assert not ok and "d（破壞性）" in message and "db_revision=c " in message, message
    assert not rollback_verdict(ab, everything, tolerant=True)[0], "跨過的裡面只要有一支破壞性就擋"
    # 由人 downgrade 之後：以告知的 revision 為準，但目標映像要認得它
    assert rollback_verdict(abc, {}, tolerant=False, db_revision="c")[0]
    assert not rollback_verdict(abc, {}, tolerant=True, db_revision="d")[0]

    assert promote_verdict(abc, abc) == (True, "這次晉升沒有新的 migration")
    ok, message = promote_verdict(everything, ab)
    assert ok and "2 支" in message and "不會自動回退" in message, message
    assert "不會自動回退" not in promote_verdict(abc, ab)[1]
    ok, message = promote_verdict(upto("a", "c"), abc)
    assert not ok and "b" in message, "映像缺了已套用的 revision 必須擋"

    # 回退（v0.2.1）與其後的 hotfix（v0.2.2）映像較舊，資料庫仍是 v0.2.0 套用的：三個都要算
    tags = {(0, 1, 0): "A", (0, 2, 0): "B", (0, 2, 1): "A", (0, 2, 2): "H"}
    assert release_line(tags) == [(0, 2, 0), (0, 2, 1), (0, 2, 2)]

    # 讀映像：只取 `COPY … /app/alembic` 那一層，不能取到 alembic.ini 或繼承來的層
    manifest = {"layers": [{"digest": d} for d in ("base", "ini", "alembic")]}
    history = [
        {"created_by": "RUN pip install alembic"},
        {"created_by": "ENV A=1", "empty_layer": True},
        {"created_by": "COPY --chown=u:u backend/alembic.ini /app/alembic.ini # buildkit"},
        {"created_by": "COPY --chown=u:u backend/alembic /app/alembic # buildkit"},
    ]
    assert _registry.copy_layer(manifest, {"history": history}, ALEMBIC_DIR) == "alembic"
    for bad_history in (history[:3], [*history, {"created_by": "COPY x /app/other"}]):
        try:
            _registry.copy_layer(manifest, {"history": bad_history}, ALEMBIC_DIR)
        except ValueError:
            continue
        raise AssertionError("對不到剛好一層必須報錯")

    # 兩邊以環境變數名稱相認：改名或移走時這裡要紅，否則每次跨過 migration 的回退都會被誤擋
    script = Path("apps/components/plain-deployment-backend/run_migrations.py").read_text(encoding="utf-8")
    assert _tolerant() and TOLERANT_ENV in script, f"{PROD_OVERLAY} 與 run_migrations.py 都要有 {TOLERANT_ENV}"
    print("[migration_gate] selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if sys.argv[1:] == ["--selftest"] else main(sys.argv[1:]))
