#!/usr/bin/env python3
"""
check-trivy-ignore-policy.py

`ci/security/trivy-ignore.rego`（trivy config 的 --ignore-policy）的格式守門：豁免只能綁具體資源、
要有理由或追蹤 issue，且不能有人偷加一條無條件的 `ignore`。

為什麼要守格式：rego 是程式，不是清單。`ignore if { true }` 或一條 `msg: ^.*` 就能讓整個 trivy-config 失效，
而 trivy 照樣綠燈——豁免機制本身的退化沒有任何東西會發現。規則：

  - `ignore` 規則必須恰為 `default ignore := false` 加兩條標準 `ignore if`（approved／transitional），
    規則本體逐字比對。
  - 每筆豁免一行：{"id": "KSV-NNNN", "msg": `^…`, "why"|"issue": "…"},
  - msg 必須以 ^ 開頭，且不得含 .* 或 .+（避免一條 regex 蓋掉整個 kind）。
  - approved 的 why 不得為空；transitional 的 issue 必須是本專案 issue URL。

只用標準庫。

Usage:
  python3 ci/scripts/check-trivy-ignore-policy.py [path/to/trivy-ignore.rego]
  python3 ci/scripts/check-trivy-ignore-policy.py --selftest

Exit 0 通過，1 有違規。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SCRIPT_NAME = "check-trivy-ignore-policy"
DEFAULT_REGO = Path(__file__).resolve().parents[1] / "security" / "trivy-ignore.rego"

_REGO_ENTRY = re.compile(
    r'^\{"id": "(?P<id>KSV-\d{4})", "msg": `(?P<msg>[^`]+)`, '
    r'"(?P<key>why|issue)": "(?P<val>[^"]*)"\},$'
)
_ISSUE_URL = re.compile(r"^https://gitlab\.com/thuaisse-lab/chepb-1150011621/-/issues/\d+$")
_CANONICAL_IGNORE = (
    "ignore if {\n"
    '\tinput.Type == "misconfiguration"\n'
    "\tsome e in {block}\n"
    "\tinput.ID == e.id\n"
    "\tregex.match(e.msg, input.Message)\n"
    "}"
)


def _block(text: str, name: str) -> list[tuple[int, str]] | None:
    lines = text.splitlines()
    try:
        start = lines.index(f"{name} := [")
    except ValueError:
        return None
    out: list[tuple[int, str]] = []
    for i in range(start + 1, len(lines)):
        s = lines[i].strip()
        if s == "]":
            return out
        out.append((i + 1, s))
    return None


def check_rego_text(text: str, path: str = "trivy-ignore.rego") -> list[str]:
    errors: list[str] = []
    ignore_heads = re.findall(r"^[ \t]*ignore\b.*$", text, flags=re.MULTILINE)
    if len(ignore_heads) != 2 or text.count("default ignore := false") != 1:
        errors.append(
            f"{path}: `ignore` 規則必須恰為 `default ignore := false` 加兩條標準 "
            f"`ignore if`（approved／transitional），實際找到：{ignore_heads}"
        )
    for block in ("approved", "transitional"):
        if _CANONICAL_IGNORE.replace("{block}", block) not in text:
            errors.append(f"{path}: 缺少或改動了 `some e in {block}` 的標準 ignore 規則本體")

    for block, key in (("approved", "why"), ("transitional", "issue")):
        entries = _block(text, block)
        if entries is None:
            errors.append(f"{path}: 找不到 `{block} := [` … `]` 區塊")
            continue
        for n, s in entries:
            if not s or s.startswith("#"):
                continue
            m = _REGO_ENTRY.match(s)
            if not m:
                errors.append(f'{path}:{n}: 格式不符，須為一行 {{"id": "KSV-NNNN", "msg": `^…`, "{key}": "…"}},')
                continue
            msg, val = m.group("msg"), m.group("val").strip()
            if m.group("key") != key:
                errors.append(f"{path}:{n}: {block} 區塊的條目必須用 `{key}`")
            if not msg.startswith("^") or ".*" in msg or ".+" in msg:
                errors.append(f"{path}:{n}: msg 必須以 ^ 開頭且不得含 .* 或 .+（要鎖定具體資源）")
            if key == "why" and not val:
                errors.append(f"{path}:{n}: approved 條目的 why（豁免理由）不得為空")
            if key == "issue" and not _ISSUE_URL.match(val):
                errors.append(f"{path}:{n}: transitional 條目的 issue 必須是本專案 issue URL")
    return errors


def _selftest() -> int:
    good = DEFAULT_REGO.read_text(encoding="utf-8")
    assert check_rego_text(good) == [], check_rego_text(good)

    def broken(old: str, new: str) -> list[str]:
        assert old in good, f"selftest 前提失效：rego 裡找不到 {old!r}"
        return check_rego_text(good.replace(old, new, 1))

    cases = {
        "msg 含 .*": ("`^Role 'chepb-developer' `", "`^Role .*`"),
        "msg 含 .+": ("`^Role 'chepb-developer' `", "`^Role .+`"),
        "msg 不以 ^ 開頭": ("`^Role 'chepb-developer' `", "`Role 'chepb-developer' `"),
        "approved 的 why 空白": ('"why": "pods/exec', '"why": "", "x": "pods/exec'),
        "approved 缺 why 改用 issue": ('"why": "pods/exec 刻意開放給工程師 debug；roles.yaml 的 SECURITY NOTE 記錄決策與補償（k8s audit log）"', '"issue": "https://gitlab.com/thuaisse-lab/chepb-1150011621/-/issues/1"'),
        "transitional 的 issue 不是本專案 URL": ("/-/issues/13", "/-/issues/x"),
        "transitional 的 issue 指到別的專案": ("thuaisse-lab/chepb-1150011621/-/issues/13", "elsewhere/other/-/issues/13"),
        "第三條 ignore if（無條件豁免）": ("default ignore := false\n", "default ignore := false\n\nignore if {\n\ttrue\n}\n"),
        "拿掉 default": ("default ignore := false\n", ""),
        "標準 ignore 本體被改動": ('\tinput.ID == e.id\n\tregex.match(e.msg, input.Message)\n}\n\nignore if {\n\tinput.Type == "misconfiguration"\n\tsome e in transitional', '\tregex.match(e.msg, input.Message)\n}\n\nignore if {\n\tinput.Type == "misconfiguration"\n\tsome e in transitional'),
        "id 不是 KSV-NNNN": ('"id": "KSV-0053"', '"id": "AVD-KSV-0053"'),
        "條目寫成多行": ('{"id": "KSV-0053", ', '{"id": "KSV-0053",\n\t\t'),
    }
    for name, (old, new) in cases.items():
        assert broken(old, new), f"selftest 失敗：「{name}」應該被擋下"
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


def main(argv: list[str]) -> int:
    path = Path(argv[0]) if argv else DEFAULT_REGO
    errors = check_rego_text(path.read_text(encoding="utf-8"), str(path))
    if errors:
        print(f"[{SCRIPT_NAME}] FAIL", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    print(f"[{SCRIPT_NAME}] OK：{path} 格式與理由齊全")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main(sys.argv[1:]))
