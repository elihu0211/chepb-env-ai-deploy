#!/usr/bin/env python3
"""
check-upstream-advisories.py

拿部署中的版本比對上游專案自己發布的安全公告（`GET /repos/<owner>/<repo>/security-advisories`）。有些專案
（LiteLLM）的公告只在那裡、不進全球漏洞庫，Trivy 掃不到。

版本取自映像清單（audit 的 `deployed-images.txt`）的 tag。只看 high／critical，判定依版本線（major.minor）：

- 紅燈：受影響，且同一個大版本內有更高的修復版。本線有修復版就指向本線；本線沒有（上游只修在較新的線）
  也紅燈，否則停在不再收修復的線上永遠不會被提醒。
- 警告：受影響，但上游沒列修復版、只修在下一個大版本，或範圍字串讀不懂。

同一公告常是各線一條範圍、上界互相重疊（`< 26.4.14`、`< 26.6.5`、`< 26.7.1`），所以先看本線的修復版是否
已經追上，才看範圍。追蹤清單見 COMPONENTS；清單裡的元件不在映像清單、或 tag 讀不出版本，視為檢查壞掉。

查證為不受影響的公告寫進 `ci/security/deployed-images.openvex.json`（OpenVEX，Trivy 掃描共用）：綁
`<PURL>@<版本>`，換版即失效；仍列在輸出裡，不算紅燈。自測會驗這份檔的格式。

結束碼：0 沒有可修復的；1 有可修復的；2 無法檢查。

Usage:
  python3 ci/scripts/check-upstream-advisories.py <映像清單> [--summary <markdown 輸出檔>]
  python3 ci/scripts/check-upstream-advisories.py --selftest
"""

from __future__ import annotations

import argparse
import http.client
import json
import operator
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCRIPT_NAME = "check-upstream-advisories"
SEVERITIES = ("critical", "high")
# URLError 與逾時是 OSError；ValueError 涵蓋回應不是 JSON。
FETCH_ERRORS = (OSError, ValueError, http.client.HTTPException)
VEX_PATH = Path(__file__).resolve().parents[1] / "security" / "deployed-images.openvex.json"
# OpenVEX 對 not_affected 的標準理由。
JUSTIFICATIONS = frozenset({
    "component_not_present", "vulnerable_code_not_present", "vulnerable_code_not_in_execute_path",
    "vulnerable_code_cannot_be_controlled_by_adversary", "inline_mitigations_already_exist",
})

Vex = dict[tuple[str, str], str]  # (漏洞 ID, PURL@版本) → impact_statement


@dataclass(frozen=True)
class Component:
    name: str
    advisories: str  # 公告所在的 GitHub repo
    image: str  # 映像 repo，不含 tag／digest
    purl: str  # VEX 用的套件識別，不含版本
    skip_packages: tuple[str, ...] = ()  # 公告裡不在伺服器映像內的套件


COMPONENTS = (
    Component("LiteLLM", "BerriAI/litellm", "ghcr.io/berriai/litellm-non_root", "pkg:pypi/litellm"),
    # keycloak-policy-enforcer 是客戶端函式庫，版本號自成一套。
    Component(
        "Keycloak", "keycloak/keycloak", "ghcr.io/kmenv/chepb-env-ai/kc",
        "pkg:maven/org.keycloak/keycloak-services", ("policy-enforcer",),
    ),
    Component("SeaweedFS", "seaweedfs/seaweedfs", "chrislusf/seaweedfs", "pkg:golang/github.com/seaweedfs/seaweedfs"),
    Component("Valkey", "valkey-io/valkey", "valkey/valkey", "pkg:generic/valkey"),
)


@dataclass(frozen=True, order=True)
class Version:
    key: tuple[int, int, int, int, int]  # major, minor, patch, 階段(dev<rc<正式), 階段序號
    text: str = field(compare=False)

    @property
    def major(self) -> int:
        return self.key[0]

    @property
    def line(self) -> tuple[int, int]:
        return self.key[0], self.key[1]


_PRE = r"(?:[-.]?(dev|rc)[-.]?(\d+))?"
_VERSION = re.compile(rf"v?(\d+)\.(\d+)(?:\.(\d+))?{_PRE}")
_PHASES = {"dev": 0, "rc": 1, None: 2}
_VER = r"v?\d+\.\d+(?:\.\d+)?(?:[-.]?(?:dev|rc)[-.]?\d+)?"
_CLAUSE = re.compile(rf"\s*(<=|>=|=>|<|>|=)?\s*({_VER})\s*")
_SPAN = re.compile(rf"\s*({_VER})\s+(?:through|-)\s+({_VER})\s*")
_OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "=": operator.eq}

Intervals = list[list[tuple[str, Version]]]  # 聯集；每一段內的條件取交集


def _version(m: re.Match[str]) -> Version:
    major, minor, patch, phase, num = m.groups()
    return Version((int(major), int(minor), int(patch or 0), _PHASES[phase], int(num or 0)), m[0].removeprefix("v"))


def parse_version(text: str) -> Version | None:
    """開頭的版本號；後面的 `-stable`、`-events-0.71`、`-alpine` 之類忽略。"""
    m = _VERSION.match(text)
    return _version(m) if m else None


def _require(text: str) -> Version:
    version = parse_version(text)
    if version is None:
        raise ValueError(f"讀不出版本：{text!r}")
    return version


def versions_in(text: str | None) -> list[Version]:
    return [_version(m) for m in _VERSION.finditer(text or "")]


def parse_range(text: str | None) -> Intervals | None:
    """上游的範圍字串沒有固定格式。讀不懂回 None，不猜。

    逗號有兩種用法：`>= a, < b` 是一段；`<= a, <= b` 是各線各一段。下界接上界湊成一段，其餘各自成段。
    """
    intervals: Intervals = []
    lower: list[tuple[str, Version]] = []
    for clause in re.split(r",|\|\|", text or ""):
        if not clause.strip():
            continue
        if span := _SPAN.fullmatch(clause):
            intervals.append([(">=", _require(span[1])), ("<=", _require(span[2]))])
            continue
        m = _CLAUSE.fullmatch(clause)
        if not m:
            return None
        op = {None: "=", "=>": ">="}.get(m[1], m[1])
        bound = (op, _require(m[2]))
        if op in (">", ">="):
            if lower:
                intervals.append(lower)
            lower = [bound]
        elif op in ("<", "<="):
            intervals.append([*lower, bound])
            lower = []
        else:
            intervals.append([bound])
    if lower:
        intervals.append(lower)
    return intervals or None


def contains(intervals: Intervals, version: Version) -> bool:
    return any(all(_OPS[op](version, bound) for op, bound in interval) for interval in intervals)


@dataclass(frozen=True)
class Verdict:
    fix: Version | None  # None：沒有可以直接升的修復版
    note: str


def judge(current: Version, advisory: dict[str, Any], skip_packages: tuple[str, ...] = ()) -> Verdict | None:
    """不受影響回 None。"""
    entries = [
        e for e in advisory.get("vulnerabilities") or []
        if not any(s in ((e.get("package") or {}).get("name") or "") for s in skip_packages)
    ]
    if advisory.get("vulnerabilities") and not entries:
        return None
    fixes = sorted({v for e in entries for v in versions_in(e.get("patched_versions"))})
    own = [v for v in fixes if v.line == current.line]
    if own and current >= own[-1]:
        return None

    hit, unreadable = False, not entries
    for entry in entries:
        entry_fixes = versions_in(entry.get("patched_versions"))
        if entry_fixes and current >= max(entry_fixes):
            continue
        intervals = parse_range(entry.get("vulnerable_version_range"))
        if intervals is None:
            unreadable = True
        elif contains(intervals, current):
            hit = True
    if not hit and not unreadable:
        return None

    caveat = "" if hit else "（範圍字串讀不懂，請人工確認）"
    if own:
        return Verdict(own[-1], f"本線修復版 {own[-1].text}{caveat}")
    later = [v for v in fixes if v > current and v.major == current.major]
    if later:
        return Verdict(later[0], f"本線沒有修復版，至少升到 {later[0].text}{caveat}")
    return Verdict(None, f"沒有可直接升的修復版（上游未列，或只在下一個大版本）{caveat}")


def clearing_version(current: Version, advisories: list[dict[str, Any]], skip_packages: tuple[str, ...]) -> Version | None:
    """大版本內最小的、不再有可修復公告的正式版。"""
    fixes = {
        v for a in advisories for e in a.get("vulnerabilities") or []
        for v in versions_in(e.get("patched_versions")) if v > current and v.major == current.major and v.key[3] == _PHASES[None]
    }
    for candidate in sorted(fixes):
        verdicts = (judge(candidate, a, skip_packages) for a in advisories)
        if not any(v and v.fix for v in verdicts):
            return candidate
    return None


def split_image(ref: str) -> tuple[str, str]:
    """`docker.io/a/b:tag@sha256:…` → (`a/b`, `tag`)；沒有 tag 時第二項是空字串。"""
    name = ref.split("@", 1)[0].removeprefix("docker.io/")
    colon, slash = name.rfind(":"), name.rfind("/")
    return (name[:colon], name[colon + 1:]) if colon > slash else (name, "")


def deployed_versions(images: list[str], component: Component) -> tuple[list[Version], list[str]]:
    versions: set[Version] = set()
    errors: list[str] = []
    for ref in images:
        repo, tag = split_image(ref)
        if repo != component.image:
            continue
        if version := parse_version(tag):
            versions.add(version)
        else:
            errors.append(f"{component.name}：{ref} 的 tag 讀不出版本，清單要寫成 `:<版本>@sha256:…`")
    if not versions and not errors:
        errors.append(f"{component.name}：映像清單裡沒有 {component.image}。元件換了映像或移除了，就改 {SCRIPT_NAME}.py 的 COMPONENTS")
    return sorted(versions), errors


def load_vex(path: Path) -> Vex:
    """格式不合就 raise：沒寫理由或沒綁版本的條目等於忽略清單。"""
    table: Vex = {}
    for statement in json.loads(path.read_text(encoding="utf-8"))["statements"]:
        vulnerability = statement["vulnerability"]["name"]
        products = [product["@id"] for product in statement["products"]]
        if (
            statement.get("status") != "not_affected"
            or statement.get("justification") not in JUSTIFICATIONS
            or not statement.get("impact_statement", "").strip()
            or not products
            or not all(re.search(r"@[^/@]+$", product) for product in products)
        ):
            raise ValueError(f"{path.name} 的 {vulnerability} 要是 not_affected、有標準理由與說明、PURL 帶版本")
        for product in products:
            table[vulnerability, product] = statement["impact_statement"]
    return table


def fetch_advisories(repo: str) -> list[dict[str, Any]]:
    url: str | None = f"https://api.github.com/repos/{repo}/security-advisories?per_page=100"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": SCRIPT_NAME}
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    items: list[dict[str, Any]] = []
    while url:
        links = ""
        for attempt in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
                    items += json.load(resp)
                    links = resp.headers.get("Link") or ""
                break
            except FETCH_ERRORS:
                if attempt == 2:
                    raise
                time.sleep(5 * (attempt + 1))
        following = re.search(r'<([^>]+)>;\s*rel="next"', links)
        url = following[1] if following else None
    return items


def check(images: list[str], fetch=fetch_advisories, vex: Vex | None = None) -> tuple[int, list[str], list[str]]:
    """回傳（結束碼, log 行, markdown 摘要行）。"""
    log: list[str] = []
    summary = ["## 上游專案公告（high／critical）", "", "| 元件 | 版本 | 嚴重度 | 公告 | 處置 |", "|---|---|---|---|---|"]
    broken = fixable = False
    for component in COMPONENTS:
        versions, errors = deployed_versions(images, component)
        try:
            advisories = fetch(component.advisories) if versions else []
            # 追蹤的專案都有公告；拿到空清單代表 API 或權限變了，不能當成沒問題。
            if versions and not advisories:
                errors.append(f"{component.name}：{component.advisories} 回了空的公告清單")
        except FETCH_ERRORS as exc:
            advisories = []
            errors.append(f"{component.name}：讀不到 {component.advisories} 的公告（{exc}）")
        for error in errors:
            broken = True
            log.append(f"::error title=上游公告無法檢查::{error}")
        if not advisories:
            continue

        relevant = [
            a for a in advisories
            if a.get("severity") in SEVERITIES and a.get("state", "published") == "published" and not a.get("withdrawn_at")
        ]
        for current in versions:
            product = f"{component.purl}@{current.text}"
            found, excused = [], []
            for advisory in relevant:
                if verdict := judge(current, advisory, component.skip_packages):
                    ids = (advisory.get("ghsa_id"), advisory.get("cve_id"))
                    bucket = excused if any((i, product) in (vex or {}) for i in ids) else found
                    bucket.append((advisory, verdict))
            found.sort(key=lambda item: (item[1].fix is None, SEVERITIES.index(item[0]["severity"]), item[0]["ghsa_id"]))
            upgradable = sum(1 for _, v in found if v.fix)
            label = f"{component.name} {current.text}"
            log.append(f"=== {label}：可修復 {upgradable}、其他 {len(found) - upgradable}、VEX 不受影響 {len(excused)} ===")
            for advisory, _ in excused:
                log.append(f"  {advisory['severity']:<8} {advisory['ghsa_id']}  查證為不受影響（{VEX_PATH.name}）")
                link = f"[{advisory['ghsa_id']}]({advisory.get('html_url', '')})"
                summary.append(f"| {component.name} | {current.text} | {advisory['severity']} | {link} | 不受影響（VEX） |")
            for advisory, verdict in found:
                log.append(f"  {advisory['severity']:<8} {advisory['ghsa_id']}  {verdict.note}")
                link = f"[{advisory['ghsa_id']}]({advisory.get('html_url', '')})"
                summary.append(f"| {component.name} | {current.text} | {advisory['severity']} | {link} | {verdict.note} |")
            if upgradable:
                fixable = True
                clear = clearing_version(current, relevant, component.skip_packages)
                advice = f"上游 {clear.text} 起沒有可修復的公告（升版前確認映像有發這個版本）" if clear else "沒有單一版本能清掉全部，逐筆看處置"
                log.append(f"::error title={label} 有可修復的上游公告::{upgradable} 則 high／critical；{advice}")
                summary.append(f"| **{component.name}** | {current.text} | | | **{advice}** |")
            if len(found) > upgradable:
                log.append(f"::warning title={label} 有無法直接升版解決的公告::{len(found) - upgradable} 則，見本 step 的 log")
    return (2 if broken else 1 if fixable else 0), log, summary


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog=SCRIPT_NAME)
    parser.add_argument("images", help="映像清單，一行一個")
    parser.add_argument("--summary", help="markdown 摘要輸出檔")
    args = parser.parse_args(argv)
    images = [line.strip() for line in Path(args.images).read_text(encoding="utf-8").splitlines() if line.strip()]
    try:
        vex = load_vex(VEX_PATH)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"::error title=上游公告無法檢查::讀不到或格式不合的 VEX：{exc}")
        return 2
    code, log, summary = check(images, vex=vex)
    print("\n".join(log))
    if args.summary:
        Path(args.summary).write_text("\n".join(summary) + "\n", encoding="utf-8")
    return code


def _selftest() -> int:
    v = _require

    def adv(*entries: tuple[str, str | None], severity: str = "high", package: str = "x", **extra: Any) -> dict[str, Any]:
        return {
            "ghsa_id": "GHSA-test", "severity": severity, **extra,
            "vulnerabilities": [
                {"package": {"name": package}, "vulnerable_version_range": r, "patched_versions": p} for r, p in entries
            ],
        }

    def note(current: str, advisory: dict[str, Any]) -> str:
        verdict = judge(v(current), advisory)
        return verdict.note if verdict else ""

    def fix(current: str, advisory: dict[str, Any]) -> str | None:
        """'-' 不受影響；None 受影響但沒得直接升；否則是要升到的版本。"""
        verdict = judge(v(current), advisory)
        if verdict is None:
            return "-"
        return verdict.fix.text if verdict.fix else None

    # 版本排序與 tag 解讀
    assert v("1.114.0.dev1") < v("1.114.0rc1") < v("1.114.0-rc.2") < v("1.114.0") < v("1.114.1")
    assert v("v1.106.6") == v("1.106.6-stable")
    assert v("26.8.2-events-0.71") == v("26.8.2") and v("4.57") > v("4.9")
    assert parse_version("main-latest") is None and parse_version("") is None

    # 各線各有修復版（LiteLLM 的寫法：最舊那段沒有下界）
    lines = adv(
        ("< 1.108.33", "1.108.33"), (">= 1.109.0, < 1.112.9", "1.112.9"), (">= 1.113.0rc1, < 1.113.7", "1.113.7")
    )
    assert fix("1.112.8", lines) == "1.112.9" and fix("1.112.9", lines) == "-"
    assert fix("1.113.0", lines) == "1.113.7" and fix("1.113.7", lines) == "-"
    assert fix("1.108.33", lines) == "-"
    assert fix("1.106.6", lines) == "1.108.33", "本線沒有修復版也要指出可升的版本，不能當成沒事"
    assert "本線沒有修復版" in note("1.106.6", lines)

    # 各線上界互相重疊：本線已追上就不能被別線的 `<` 算成受影響
    overlap = adv(("< 26.4.14", "26.4.14"), ("< 26.6.5", "26.6.5"), ("< 26.7.1", "26.7.1"))
    assert fix("26.4.14", overlap) == "-" and fix("26.6.5", overlap) == "-" and fix("26.8.2", overlap) == "-"
    assert fix("26.4.13", overlap) == "26.4.14" and fix("26.5.0", overlap) == "26.6.5"
    # 上游打錯上界（`< 26.37.1`）：已超過列出的修復版就是修好了
    assert fix("26.8.2", adv(("< 26.37.1", "26.7.1"))) == "-"

    # 逗號當聯集（Valkey）與當多段區間（Keycloak）
    union = adv(("<= 9.2.0-rc2, <= 9.1.3, <= 8.0.12", "9.2.0, 9.1.4, 8.0.13"))
    assert fix("8.0.13", union) == "-" and fix("8.0.12", union) == "8.0.13" and fix("9.2.1", union) == "-"
    spans = adv(("< 26.2.14, >= 26.3.0, < 26.4.10, >= 26.5.0, < 26.5.5", "26.2.14, 26.4.10, 26.5.5, 26.6.0"))
    assert fix("26.4.9", spans) == "26.4.10" and fix("26.4.10", spans) == "-" and fix("26.2.15", spans) == "-"
    prose = adv(("7.2.10 and below, 8.0.5 and below", "7.2.11 and above, 8.0.6 and above"))
    assert fix("8.0.13", prose) == "-" and fix("9.2.1", prose) == "-" and fix("8.0.5", prose) == "8.0.6"

    # 下界、單一版本、`through`、`=>`
    assert fix("1.90.0", adv((">= 1.91.0, < 1.100.4", "1.100.4"))) == "-"
    assert fix("4.47", adv(("4.47", ""))) is None and fix("4.48", adv(("4.47", ""))) == "-"
    assert fix("4.42", adv(("4.24 through 4.42", ""))) is None and fix("4.43", adv(("4.24 through 4.42", ""))) == "-"
    assert fix("9.0.1", adv(("=>9.0.0, <= 9.0.2", "9.0.3"))) == "9.0.3"

    # 只能警告：沒列修復版、只在下一個大版本、範圍讀不懂
    assert fix("4.57", adv((">= 4.34", None))) is None
    assert fix("26.8.2", adv(("< 27.0.1", "27.0.1"))) is None
    assert fix("4.57", adv(("<latest", ""))) is None and "讀不懂" in note("4.57", adv(("<latest", "")))
    assert fix("4.57", adv()) is None, "沒有任何受影響套件的資料時不能當成沒事"
    assert judge(v("26.0.1"), adv(("< 26.0.10", "26.0.10"), package="keycloak-policy-enforcer"), ("policy-enforcer",)) is None

    # 清掉全部可修復公告的版本
    both = [lines, adv(("< 1.106.9", "1.106.9"), ("< 1.108.6", "1.108.6"))]
    assert clearing_version(v("1.106.6"), both, ()) == v("1.108.33")

    # 映像清單
    digest = "@sha256:" + "0" * 64
    litellm, keycloak, seaweedfs, valkey = COMPONENTS
    images = [
        f"ghcr.io/berriai/litellm-non_root:v1.106.6{digest}",
        "ghcr.io/kmenv/chepb-env-ai/kc:26.8.2-events-0.71",
        f"ghcr.io/kmenv/chepb-env-ai/kc:26.8.2-events-0.71{digest}",
        "quay.io/adorsys/keycloak-config-cli:6.6.0-26.8.1",
        "docker.io/chrislusf/seaweedfs:4.57",
        "valkey/valkey:8.0.13", "valkey/valkey:9.2.1", "oliver006/redis_exporter:v1.99.0",
    ]
    assert [x.text for x in deployed_versions(images, keycloak)[0]] == ["26.8.2"]
    assert [x.text for x in deployed_versions(images, valkey)[0]] == ["8.0.13", "9.2.1"]
    assert [x.text for x in deployed_versions(images, seaweedfs)[0]] == ["4.57"]
    assert deployed_versions([f"ghcr.io/berriai/litellm-non_root{digest}"], litellm)[1], "只釘 digest 要失敗"
    assert deployed_versions([], litellm)[1], "元件從清單消失要失敗"

    # 結束碼
    def run(advisories: list[dict[str, Any]], imgs: list[str] = images) -> int:
        return check(imgs, lambda _: advisories)[0]

    assert run([adv(("< 0.1.0", "0.1.0"))]) == 0
    assert run([adv((">= 0.1.0", None))]) == 0, "沒有修復版只警告"
    assert run([adv(("< 1.108.0", "1.108.0"))]) == 1
    assert run([adv(("< 1.108.0", "1.108.0"), severity="medium")]) == 0
    assert run([adv(("< 1.108.0", "1.108.0"), withdrawn_at="2026-01-01")]) == 0
    assert run([]) == 2, "空的公告清單視為壞掉"
    assert run([adv(("< 0.1.0", "0.1.0"))], images[1:]) == 2

    # VEX：綁元件版本，只消掉那一版
    fixable = [adv(("< 1.200.0", "1.200.0"), (">= 8.0.0, < 8.0.99", "8.0.99"))]  # 打中 LiteLLM 與 Valkey 8.0
    excuse: Vex = {("GHSA-test", "pkg:pypi/litellm@1.106.6"): "查證過"}
    assert check(images, lambda _: fixable, excuse)[0] == 1, "別的元件沒有被豁免"
    only_litellm = [adv(("< 1.108.0", "1.108.0"))]
    assert check(images, lambda _: only_litellm, excuse)[0] == 0
    assert check(images, lambda _: only_litellm, {("GHSA-test", "pkg:pypi/litellm@1.106.5"): "舊版"})[0] == 1
    load_vex(VEX_PATH)  # 庫裡那份要合格

    def rejected(**change: Any) -> bool:
        statement = {
            "vulnerability": {"name": "CVE-0"}, "products": [{"@id": "pkg:npm/a@1"}], "status": "not_affected",
            "justification": "vulnerable_code_not_present", "impact_statement": "x", **change,
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "vex.json"
            path.write_text(json.dumps({"statements": [statement]}), encoding="utf-8")
            try:
                load_vex(path)
            except ValueError:
                return True
        return False

    assert not rejected()
    assert rejected(status="under_investigation") and rejected(justification="因為")
    assert rejected(impact_statement=" ") and rejected(products=[{"@id": "pkg:npm/a"}])

    def unreachable(_: str) -> list[dict[str, Any]]:
        raise urllib.error.URLError("boom")

    assert check(images, unreachable)[0] == 2
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main(sys.argv[1:]))
