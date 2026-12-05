#!/usr/bin/env python3
"""prod 的版本 tag：`prod/v<major>.<minor>.<patch>`（Argo CD 以 tagPrefix `prod/`、targetRevision `v*` 追最高版本）。

版號規則（docs/promote-prod.md）：
- 晉升（promote-prod）：minor 加一、patch 歸零。初始 `prod/v0.0.0` 是 prod 切換到本庫時的內容。
- 回退（rollback-prod）：在要回去的 commit 上建一個更高的 patch（roll-forward），不移動、不刪除任何既有 tag。
  要回去的是「目前上線內容所屬的那次晉升」的前一次晉升。
- hotfix（手動）：在某次晉升的 commit 上只加必要變更，建一個更高的 patch tag（例 `v0.104.1`）。它的 commit 不是
  任何晉升的 commit，所以自己就是一次「晉升」，回退與自動回退都能回到它。
tag 一經建立就不動（tag ruleset `prod/*`：禁止更新與刪除）。

「晉升」＝同一個 commit 上版本最早的那個 tag：晉升 tag（patch 0）與 hotfix tag 都是；回退建的 patch tag 與它
回到的 commit 上更早的 tag 同 commit，所以不是。版本標籤（app.kubernetes.io/version）寫的是 commit 所屬的
晉升 tag 版本；hotfix 的 commit 沒有自己的晉升 tag，版本標籤是它基底的那次晉升，由 commit 內的檔案決定
（見 rollback-prod.sh），這裡以 `-` 表示「由 commit 自己決定」。

用法：讀 `git ls-remote --tags origin 'refs/tags/prod/v*'` 的輸出（stdin）。
  prod_tags.py current    → 「<tag> <commit>」：目前上線的（最高版本）
  prod_tags.py next       → 下一次晉升的 tag
  prod_tags.py rollback [--to <tag>]
                          → 「<新 tag> <commit> <回到的 tag> <版本標籤所屬的晉升 tag，或 `-`>」
                            預設回到「目前內容所屬晉升」的前一次晉升（含 hotfix）；--to 指定要回去的 tag（自動回退用：
                            回到晉升前正在上線的那一版，不是「上一次晉升」——手動回退過再晉升時兩者不同）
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


def _first_at(tags: dict[Version, str], commit: str) -> Version:
    """同一 commit 上版本最早的 tag：這個 commit 第一次上線時建的那個。"""
    return min(v for v in tags if tags[v] == commit)


def promotions(tags: dict[Version, str]) -> list[Version]:
    """每個 commit 第一次上線的 tag（晉升 tag 與 hotfix tag）；回退建的 tag 與被回到的 commit 同 commit，不算。"""
    return sorted({_first_at(tags, c) for c in set(tags.values())})


def _label(tags: dict[Version, str], commit: str) -> Version | None:
    """版本標籤所屬的晉升 tag：該 commit 上最早的晉升 tag（patch 0）。hotfix 的 commit 沒有，回 None。"""
    return min((v for v in tags if v[2] == 0 and tags[v] == commit), default=None)


def rollback(
    tags: dict[Version, str], to: Version | None = None
) -> tuple[Version, str, Version, Version | None]:
    """(新 tag, 要回去的 commit, 回到的 tag, 版本標籤所屬的晉升 tag 或 None)。

    預設：回到目前上線內容所屬那次晉升的前一次晉升（hotfix 也是一次晉升）。`to`：回到指定的 tag（可以是回退建的
    patch tag 或 hotfix tag）。第四個值是版本標籤檔（app.kubernetes.io/version）該寫的版本；hotfix 的 commit
    沒有自己的晉升 tag，回 None，由呼叫端讀 commit 內的檔案決定。
    """
    cur = current(tags)
    commit = tags[cur]
    new = (cur[0], cur[1], cur[2] + 1)
    if to is not None:
        if to not in tags:
            raise SystemExit(f"ERROR: {name(to)} 不存在")
        if tags[to] == commit:
            raise SystemExit(f"ERROR: {name(to)} 與目前上線的 {name(cur)} 是同一個 commit，沒有東西可回退")
        return new, tags[to], to, _label(tags, tags[to])
    # 目前上線的內容屬於哪一次晉升：同一 commit 上最早的 tag（回退過就是被回到的那一版）。
    origin = _first_at(tags, commit)
    older = [v for v in promotions(tags) if v < origin and tags[v] != commit]
    if not older:
        raise SystemExit(f"ERROR: {name(origin)} 之前沒有可回去的晉升")
    target = max(older)
    return new, tags[target], target, _label(tags, tags[target])


def _selftest() -> int:
    raw = "aaa\trefs/tags/prod/v0.0.0\nbbb\trefs/tags/prod/v0.1.0\nccc\trefs/tags/prod/v0.1.0^{}\nzzz\trefs/tags/dry-run/9\n"
    tags = parse(raw)
    assert tags == {(0, 0, 0): "aaa", (0, 1, 0): "ccc"}, tags
    assert current(tags) == (0, 1, 0) and next_release(tags) == (0, 2, 0)
    assert rollback(tags) == ((0, 1, 1), "aaa", (0, 0, 0), (0, 0, 0))
    # 回退後再回退：v0.2.1 = v0.1.0 的內容 → 再回到 v0.0.0
    t2 = {(0, 0, 0): "A", (0, 1, 0): "B", (0, 2, 0): "C", (0, 2, 1): "B"}
    assert rollback(t2) == ((0, 2, 2), "A", (0, 0, 0), (0, 0, 0))
    assert next_release(t2) == (0, 3, 0)
    # 版本以數字比較，不是字串
    t3 = {(0, 9, 0): "X", (0, 10, 0): "Y"}
    assert current(t3) == (0, 10, 0) and rollback(t3) == ((0, 10, 1), "X", (0, 9, 0), (0, 9, 0))
    try:
        rollback({(0, 0, 0): "A"})
    except SystemExit:
        pass
    else:
        raise AssertionError("沒有更早的晉升必須報錯")
    # v0.4.0 是壞版本，手動回退成 v0.4.1（= v0.3.0 的內容）後再晉升 v0.5.0：預設的「上一次晉升」是 v0.4.0（壞的），
    # 自動回退要用 --to 回到晉升前正在上線的 v0.4.1；它的版本標籤是原晉升 v0.3.0。
    t4 = {(0, 3, 0): "A", (0, 4, 0): "B", (0, 4, 1): "A", (0, 5, 0): "C"}
    assert rollback(t4) == ((0, 5, 1), "B", (0, 4, 0), (0, 4, 0))
    assert rollback(t4, to=(0, 4, 1)) == ((0, 5, 1), "A", (0, 4, 1), (0, 3, 0))
    for bad in ({"to": (9, 9, 9)}, {"to": (0, 5, 0)}):  # 不存在、與目前同一個 commit
        try:
            rollback(t4, **bad)
        except SystemExit:
            pass
        else:
            raise AssertionError(f"--to {bad} 必須報錯")
    # hotfix：v0.104.0 上加備份、手動建 v0.104.1（commit H，不是任何晉升的 commit）。
    t5 = {(0, 103, 0): "A", (0, 104, 0): "B", (0, 104, 1): "H"}
    assert current(t5) == (0, 104, 1) and next_release(t5) == (0, 105, 0)
    assert promotions(t5) == [(0, 103, 0), (0, 104, 0), (0, 104, 1)]
    # 目前就是 hotfix：預設回到它之前的那次晉升（只退掉 hotfix）
    assert rollback(t5) == ((0, 104, 2), "B", (0, 104, 0), (0, 104, 0))
    # 晉升 v0.105.0（C）後：預設回到 hotfix，不是 v0.104.0（會把 hotfix 的內容一起退掉）
    t6 = {**t5, (0, 105, 0): "C"}
    assert promotions(t6) == [(0, 103, 0), (0, 104, 0), (0, 104, 1), (0, 105, 0)]
    assert rollback(t6) == ((0, 105, 1), "H", (0, 104, 1), None)
    # 自動回退（--to 晉升前正在上線的 hotfix）：不再報「不屬於任何晉升 tag」
    assert rollback(t6, to=(0, 104, 1)) == ((0, 105, 1), "H", (0, 104, 1), None)
    # 回到 hotfix 後再回退（v0.105.1 ＝ hotfix 的內容）：預設不能回到壞掉的 v0.105.0，要回到 hotfix 之前的 v0.104.0
    t7 = {**t6, (0, 105, 1): "H"}
    assert rollback(t7) == ((0, 105, 2), "B", (0, 104, 0), (0, 104, 0))
    # hotfix 之上再 hotfix（v0.104.2 在 H2）：兩個 hotfix 都是晉升，回到前一個 hotfix
    t8 = {**t5, (0, 104, 2): "H2"}
    assert promotions(t8)[-2:] == [(0, 104, 1), (0, 104, 2)]
    assert rollback(t8) == ((0, 104, 3), "H", (0, 104, 1), None)
    print("[prod_tags] selftest OK")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--selftest"]:
        return _selftest()
    to: Version | None = None
    if len(argv) == 3 and argv[0] == "rollback" and argv[1] == "--to":
        m = re.fullmatch(r"prod/v(\d+)\.(\d+)\.(\d+)", argv[2])
        if m is None:
            print(f"ERROR: --to 要寫 prod/vX.Y.Z：{argv[2]}", file=sys.stderr)
            return 2
        to, argv = (int(m[1]), int(m[2]), int(m[3])), argv[:1]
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
        new, commit, target, label = rollback(tags, to)
        print(name(new), commit, name(target), name(label) if label else "-")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
