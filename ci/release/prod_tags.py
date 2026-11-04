#!/usr/bin/env python3
"""prod 的版本 tag：`prod/v<major>.<minor>.<patch>`（Argo CD 以 tagPrefix `prod/`、targetRevision `v*` 追最高版本）。

版號規則（docs/release-prod.md）：
- 發版（release-prod）：minor 加一、patch 歸零。初始 `prod/v0.0.0` 是 prod 切換到本庫時的內容。
- 回退（rollback-prod）：在要回去的 commit 上建一個更高的 patch（roll-forward），不移動、不刪除任何既有 tag。
  要回去的是「目前上線內容所屬的那次發版」的前一次發版。
tag 一經建立就不動（protected tag `prod/*`）。

用法：讀 `git ls-remote --tags origin 'refs/tags/prod/v*'` 的輸出（stdin）。
  prod_tags.py current    → 「<tag> <commit>」：目前上線的（最高版本）
  prod_tags.py next       → 下一次發版的 tag
  prod_tags.py rollback   → 「<新 tag> <commit> <回到的 tag>」
  prod_tags.py --selftest
"""

from __future__ import annotations

import re
import sys

_TAG = re.compile(r"^refs/tags/prod/v(\d+)\.(\d+)\.(\d+)(\^\{\})?$")

Version = tuple[int, int, int]


def parse(ls_remote: str) -> dict[Version, str]:
    """版本 → commit；annotated tag 取 peeled（^{}）的 commit。"""
    plain: dict[Version, str] = {}
    peeled: dict[Version, str] = {}
    for line in ls_remote.splitlines():
        sha, _, ref = line.partition("\t")
        m = _TAG.match(ref.strip())
        if m:
            v = (int(m[1]), int(m[2]), int(m[3]))
            (peeled if m[4] else plain)[v] = sha.strip()
    return {v: peeled.get(v, sha) for v, sha in plain.items()}


def name(v: Version) -> str:
    return f"prod/v{v[0]}.{v[1]}.{v[2]}"


def current(tags: dict[Version, str]) -> Version:
    if not tags:
        raise SystemExit("ERROR: origin 上沒有任何 prod/v* tag（初始的 prod/v0.0.0 在切換時建立）")
    return max(tags)


def next_release(tags: dict[Version, str]) -> Version:
    major, minor, _ = current(tags)
    return (major, minor + 1, 0)


def rollback(tags: dict[Version, str]) -> tuple[Version, str, Version]:
    cur = current(tags)
    commit = tags[cur]
    releases = sorted(v for v in tags if v[2] == 0)
    # 目前上線的內容屬於哪一次發版：同一 commit 上最早的發版 tag（回退過就是被回到的那一版）。
    origin = min((v for v in releases if tags[v] == commit), default=cur)
    older = [v for v in releases if v < origin and tags[v] != commit]
    if not older:
        raise SystemExit(f"ERROR: {name(origin)} 之前沒有可回去的發版")
    target = max(older)
    return (cur[0], cur[1], cur[2] + 1), tags[target], target


def _selftest() -> int:
    raw = "aaa\trefs/tags/prod/v0.0.0\nbbb\trefs/tags/prod/v0.1.0\nccc\trefs/tags/prod/v0.1.0^{}\nzzz\trefs/tags/rehearsal/9\n"
    tags = parse(raw)
    assert tags == {(0, 0, 0): "aaa", (0, 1, 0): "ccc"}, tags
    assert current(tags) == (0, 1, 0) and next_release(tags) == (0, 2, 0)
    assert rollback(tags) == ((0, 1, 1), "aaa", (0, 0, 0))
    # 回退後再回退：v0.2.1 = v0.1.0 的內容 → 再回到 v0.0.0
    t2 = {(0, 0, 0): "A", (0, 1, 0): "B", (0, 2, 0): "C", (0, 2, 1): "B"}
    assert rollback(t2) == ((0, 2, 2), "A", (0, 0, 0))
    assert next_release(t2) == (0, 3, 0)
    # 版本以數字比較，不是字串
    t3 = {(0, 9, 0): "X", (0, 10, 0): "Y"}
    assert current(t3) == (0, 10, 0) and rollback(t3) == ((0, 10, 1), "X", (0, 9, 0))
    try:
        rollback({(0, 0, 0): "A"})
    except SystemExit:
        pass
    else:
        raise AssertionError("沒有更早的發版必須報錯")
    print("[prod_tags] selftest OK")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--selftest"]:
        return _selftest()
    if len(argv) != 1 or argv[0] not in ("current", "next", "rollback"):
        print(__doc__, file=sys.stderr)
        return 2
    tags = parse(sys.stdin.read())
    if argv[0] == "current":
        v = current(tags)
        print(name(v), tags[v])
    elif argv[0] == "next":
        print(name(next_release(tags)))
    else:
        new, commit, target = rollback(tags)
        print(name(new), commit, name(target))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
