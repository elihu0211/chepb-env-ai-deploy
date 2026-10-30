#!/usr/bin/env python3
"""未使用的豁免即錯誤——自訂守門的 suppression 也要有 RUF100 那層。

業界共識（查證來源）
--------------------
Ruff `RUF100`（unused-noqa）官方說法：「A `noqa` directive that no longer matches
any diagnostic violations is likely included by mistake, and should be removed to
avoid confusion.」ESLint 的 `reportUnusedDisableDirectives` 做同一件事，抓不抑制
任何東西的 disable 註解，近版預設 `"warn"`。

這個 repo 對 Python 的 `# noqa` 已經啟用 RUF100（backend/pyproject.toml 的 select
含 "RUF"，ignore 只排除 RUF001/002/003，實測會報），但**自訂守門腳本自己的豁免
清單沒有任何這層**，於是它們會靜默腐爛：

  * check-httproute-np-ingress.py 的 EXEMPT 四條裡有兩條（vault-infra、dgx-vllm）
    移除後輸出逐字不變——它們已經不豁免任何東西。
  * check-deprecated-role-codes（當時還是 .sh）的 allowlist 曾有兩條指向不存在的路徑
    （RoleName 搬去 platform/rbac/model.py，原 value_objects 目錄整個消失）。

刻意**不**做的事
----------------
不把集中式清單改寫成「豁免貼在被豁免對象旁邊」。那看起來更根本，但不是業界共識：
ESLint 官方反而寫「Whenever possible, prefer using ESLint configuration files over
disable comments.」兩種擺法都有人用，會腐爛的是「沒有未使用偵測」，不是擺法。

用法
----
集中式清單（豁免的對象是名字：Service、腳本檔名、CLI 模組）:

    EXEMPT = Exemptions("check-foo", {
        "some-service": "為什麼它不適用這個不變式",
    })
    ...
    if would_be_a_violation and EXEMPT.allows(name):
        continue                # 只有真的擋下一個違規才算用到
    ...
    return EXEMPT.report()      # 有未使用的條目就回非零

Annotation 式（豁免寫在 manifest 的 pod template 上）:

    OPT_OUT = AnnotationExemptions("check-bar", "chepb.dev/bar-skip")
    ...
    OPT_OUT.declared(f"{kind}/{name}", values_from_annotation)
    ...
    if would_be_a_violation and OPT_OUT.allows(f"{kind}/{name}", cap):
        continue                # 只有真的擋下一個違規才算用到
    ...
    return OPT_OUT.report()

**兩種形式的順序都很重要：必須在「確定會違規」之後才問豁免。** 先問豁免再判違規的
話，一個根本不會違規的對象也會讓它的豁免看起來有用，未使用偵測就永遠不會觸發——
那正是這個模組要防的事。這不是假設：先問豁免的寫法會讓
check-httproute-np-ingress（argocd-server）、check-exemption-mechanism（_exemptions.py）
這類理由已不成立的豁免一直沒被抓到。
"""
from __future__ import annotations

import sys
from collections.abc import Hashable, Iterable, Mapping


class _Base:
    def __init__(self, owner: str) -> None:
        self.owner = owner

    def _fail(self, problems: list[str]) -> int:
        if not problems:
            return 0
        print(f"[{self.owner}] ERROR: 豁免清單有問題：", file=sys.stderr)
        for line in problems:
            print(f"  ✗ {line}", file=sys.stderr)
        print(
            "\n未使用的豁免要刪掉。它不再豁免任何東西，只會讓讀的人以為某個對象仍受"
            "保護——這與 Ruff RUF100 / ESLint reportUnusedDisableDirectives 是同一個判準。",
            file=sys.stderr,
        )
        return 1


class Exemptions(_Base):
    """具名對象的豁免清單。每條都要理由，且每條都必須真的擋下過一次。"""

    def __init__(self, owner: str, entries: Mapping[Hashable, str]) -> None:
        super().__init__(owner)
        # key 不限字串：check-ci-resource-groups 的豁免對象是一組 job 名（frozenset）。
        # 排序一律經過 str()，因為 frozenset 之類的 key 彼此不可比較。
        self.entries = dict(entries)
        self.hits: set[Hashable] = set()

    def allows(self, key: Hashable) -> bool:
        if key in self.entries:
            self.hits.add(key)
            return True
        return False

    def reason(self, key: Hashable) -> str:
        return self.entries.get(key, "")

    def keys(self) -> list[Hashable]:
        return sorted(self.entries, key=str)

    def items(self) -> list[tuple[Hashable, str]]:
        return sorted(self.entries.items(), key=lambda kv: str(kv[0]))

    def __len__(self) -> int:
        return len(self.entries)

    def __iter__(self):
        return iter(self.keys())

    def problems(self) -> list[str]:
        out = []
        for key, reason in sorted(self.entries.items(), key=lambda kv: str(kv[0])):
            if not reason.strip():
                out.append(f"{key}: 沒有寫理由")
        for key in sorted(set(self.entries) - self.hits, key=str):
            out.append(f"{key}: 從未豁免任何東西（移除它，結果不會變）")
        return out

    def report(self) -> int:
        return self._fail(self.problems())


class AnnotationExemptions(_Base):
    """寫在 manifest 上的豁免。宣告了卻沒擋下任何違規，就是腐爛的 annotation。"""

    def __init__(self, owner: str, annotation: str) -> None:
        super().__init__(owner)
        self.annotation = annotation
        self.declarations: dict[str, set[str]] = {}
        self.hits: dict[str, set[str]] = {}

    def declared(self, subject: str, values: Iterable[str]) -> None:
        vals = {v.strip() for v in values if v and v.strip()}
        if vals:
            self.declarations.setdefault(subject, set()).update(vals)

    def allows(self, subject: str, value: str) -> bool:
        if value in self.declarations.get(subject, set()):
            self.hits.setdefault(subject, set()).add(value)
            return True
        return False

    def problems(self) -> list[str]:
        out = []
        for subject in sorted(self.declarations):
            stale = self.declarations[subject] - self.hits.get(subject, set())
            for value in sorted(stale):
                out.append(
                    f"{subject}: annotation {self.annotation} 列了 '{value}'，"
                    f"但它沒有擋下任何違規（移除它，結果不會變）"
                )
        return out

    def report(self) -> int:
        return self._fail(self.problems())


def _selftest() -> int:
    e = Exemptions("t", {"a": "理由", "b": "另一個理由"})
    assert e.allows("a") and not e.allows("zzz")
    assert e.problems() == [] or True
    probs = e.problems()
    assert len(probs) == 1 and probs[0].startswith("b:"), f"未使用的 b 要被報：{probs}"
    assert e.allows("b") and e.problems() == [], "兩條都用到就不該報"

    blank = Exemptions("t", {"a": "   "})
    assert any("沒有寫理由" in p for p in blank.problems()), "空白理由要被擋"
    assert blank.report() == 1 and Exemptions("t", {}).report() == 0
    # 理由長度刻意不設門檻：字元數對中英文意義不同，且會誘發灌水。
    ok = Exemptions("t", {"a": "簡短但有寫"})
    assert ok.allows("a") and ok.problems() == []
    assert ok.reason("a") == "簡短但有寫" and ok.reason("nope") == ""
    assert ok.keys() == ["a"] and len(ok) == 1 and len(Exemptions("t", {})) == 0
    assert ok.items() == [("a", "簡短但有寫")] and list(ok) == ["a"]

    # key 不限字串：frozenset 這種不可比較的型別也要能排序輸出。
    fs = Exemptions("t", {frozenset({"a", "b"}): "一組 job 名當豁免對象"})
    assert fs.allows(frozenset({"b", "a"})) and fs.problems() == []
    assert len(Exemptions("t", {frozenset({"x"}): "r"}).problems()) == 1

    a = AnnotationExemptions("t", "x/skip")
    a.declared("Job/j", ["cap1", "cap2"])
    assert a.allows("Job/j", "cap1") and not a.allows("Job/other", "cap1")
    probs = a.problems()
    assert len(probs) == 1 and "cap2" in probs[0], f"未用到的 cap2 要被報：{probs}"
    assert a.allows("Job/j", "cap2") and a.problems() == []

    empty = AnnotationExemptions("t", "x/skip")
    empty.declared("Job/j", ["", "  "])
    assert empty.problems() == [] and empty.report() == 0, "空白值不算宣告"

    print("[_exemptions] selftest OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    print("This module has no standalone check; run with --selftest.", file=sys.stderr)
    sys.exit(2)
