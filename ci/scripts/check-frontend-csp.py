#!/usr/bin/env python3
"""
check-frontend-csp.py

前端的 Content-Security-Policy 只由 Gateway 的 HTTPRoute（`apps/overlays/<env>/gateway/httproute-frontend.yaml`
的 ResponseHeaderModifier）送出；映像內的 nginx 不送 CSP。兩區各寫一份，同一個前端、同一份 bundle，政策
必須相同，否則「staging 驗過」不代表 prod 行得通。這支守門驗渲染結果，三件事：

1. script-src 含 `'wasm-unsafe-eval'`：pdf.js 在 worker 內 `WebAssembly.instantiate` 解碼 JPEG2000／JBIG2／ICC
   色彩；依 CSP 規範，沒有它（或 `'unsafe-eval'`）WebAssembly 編譯會被擋，這幾類影像的頁面渲染不出來。
2. 整份 CSP 任何指令都不含 `'unsafe-eval'`：`'wasm-unsafe-eval'` 只放行 WebAssembly 編譯，`'unsafe-eval'`
   連 JS 的 eval()／new Function() 一起放行，兩者不可互換，也不可為了「讓 wasm 動起來」順手換成後者。
3. 兩區的 CSP 逐指令相同：指令順序與來源順序不影響語意，所以比的是「指令 → 來源集合」。

驗的是前端 rule（backendRef 指向 `chepb-frontend-active`）上的 CSP。同一個 rule 出現不只一個 CSP 標頭
也失敗：瀏覽器對多個 CSP 取交集，放寬其中一個不會生效。每區找不到前端 rule 或 CSP 時失敗，不當成通過
（守門空轉比沒有守門更糟）。

不驗 API、Keycloak 與 /basemap 的 CSP：它們是刻意不同的政策。

Usage:
  python3 ci/scripts/check-frontend-csp.py
  python3 ci/scripts/check-frontend-csp.py --selftest
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from _np_manifest_lib import APP_OVERLAYS, kustomize_build

SCRIPT_NAME = "check-frontend-csp"
FRONTEND_SERVICE = "chepb-frontend-active"
CSP_HEADER = "content-security-policy"
WASM = "'wasm-unsafe-eval'"
JS_EVAL = "'unsafe-eval'"

Csp = dict[str, frozenset[str]]


def parse_csp(value: str) -> Csp:
    """`a x y; b z` → {a: {x, y}, b: {z}}。指令名小寫（CSP 指令名不分大小寫），來源值保持原樣。"""
    directives: Csp = {}
    for part in value.split(";"):
        tokens = part.split()
        if not tokens:
            continue
        # 同名指令重複時瀏覽器只採第一個，這裡也只收第一個。
        directives.setdefault(tokens[0].lower(), frozenset(tokens[1:]))
    return directives


def frontend_csp_values(docs: list[dict[str, Any]]) -> list[str]:
    """前端 rule（backendRef 指向前端 Service）的 ResponseHeaderModifier 上所有 CSP 標頭值。"""
    values: list[str] = []
    for route in (d for d in docs if d.get("kind") == "HTTPRoute"):
        for rule in (route.get("spec") or {}).get("rules") or []:
            if not any(ref.get("name") == FRONTEND_SERVICE for ref in rule.get("backendRefs") or []):
                continue
            for flt in rule.get("filters") or []:
                if flt.get("type") != "ResponseHeaderModifier":
                    continue
                modifier = flt.get("responseHeaderModifier") or {}
                for action in ("add", "set"):
                    values += [
                        h.get("value", "")
                        for h in modifier.get(action) or []
                        if str(h.get("name", "")).lower() == CSP_HEADER
                    ]
    return values


def csp_violations(csp: Csp) -> list[str]:
    errs: list[str] = []
    script_src = csp.get("script-src")
    if script_src is None:
        errs.append("沒有 script-src 指令（會落回 default-src，且 wasm 編譯沒有明文放行）")
    elif WASM not in script_src:
        errs.append(f"script-src 缺 {WASM}：pdf.js 的 WebAssembly 解碼會被 CSP 擋下")
    for name, sources in sorted(csp.items()):
        if JS_EVAL in sources:
            errs.append(f"{name} 含 {JS_EVAL}：會放行 JS 的 eval()；只需要 {WASM}（僅 WebAssembly）")
    return errs


def diff_csp(a_name: str, a: Csp, b_name: str, b: Csp) -> list[str]:
    errs: list[str] = []
    for name in sorted(set(a) | set(b)):
        if a.get(name) == b.get(name):
            continue
        fmt = lambda s: "（無此指令）" if s is None else " ".join(sorted(s))  # noqa: E731
        errs.append(f"指令 {name} 兩區不同：{a_name}＝{fmt(a.get(name))}；{b_name}＝{fmt(b.get(name))}")
    return errs


def env_csp(env: str, docs: list[dict[str, Any]]) -> tuple[Csp | None, list[str]]:
    values = frontend_csp_values(docs)
    if not values:
        return None, [f"{env}: 渲染結果找不到前端 rule（backendRef {FRONTEND_SERVICE}）上的 Content-Security-Policy（守門會空轉）"]
    if len(values) > 1:
        return None, [f"{env}: 前端 rule 送出 {len(values)} 個 Content-Security-Policy 標頭；瀏覽器對多個 CSP 取交集，放寬其中一個不會生效"]
    csp = parse_csp(values[0])
    return csp, [f"{env}: {e}" for e in csp_violations(csp)]


def main() -> int:
    errs: list[str] = []
    policies: dict[str, Csp] = {}
    for overlay in APP_OVERLAYS:
        env = Path(overlay).name
        csp, env_errs = env_csp(env, kustomize_build(overlay))
        errs += env_errs
        if csp is not None:
            policies[env] = csp
    if len(policies) == len(APP_OVERLAYS):
        (a_name, a), (b_name, b) = sorted(policies.items())
        errs += diff_csp(a_name, a, b_name, b)
    for e in errs:
        print(f"[{SCRIPT_NAME}] ERROR: {e}", file=sys.stderr)
    if not errs:
        print(f"[{SCRIPT_NAME}] ✓ 兩區前端 CSP 相同，script-src 含 {WASM} 且沒有 {JS_EVAL}（{'、'.join(sorted(policies))}）")
    return 1 if errs else 0


def _selftest() -> int:
    good = (
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval' 'sha256-aaa'; "
        "worker-src 'self' blob:; frame-ancestors 'none'"
    )

    def route(*values: str, service: str = FRONTEND_SERVICE, action: str = "add") -> dict[str, Any]:
        headers = [{"name": "Content-Security-Policy", "value": v} for v in values]
        return {
            "kind": "HTTPRoute",
            "spec": {
                "rules": [
                    {
                        "filters": [{"type": "ResponseHeaderModifier", "responseHeaderModifier": {action: headers}}],
                        "backendRefs": [{"name": service}],
                    }
                ]
            },
        }

    # 解析：順序與大小寫不影響語意，空段落略過。
    assert parse_csp("Script-Src 'self' a;;  img-src b") == {"script-src": frozenset({"'self'", "a"}), "img-src": frozenset({"b"})}
    assert parse_csp("a x; a y") == {"a": frozenset({"x"})}, "同名指令只採第一個"

    # 從 rule 取值：add／set 都算；不是前端 Service 的 rule 不算。
    assert frontend_csp_values([route(good)]) == [good]
    assert frontend_csp_values([route(good, action="set")]) == [good]
    assert frontend_csp_values([route(good, service="chepb-backend-active")]) == []
    assert frontend_csp_values([{"kind": "ConfigMap"}]) == []

    # 規則 1、2。
    assert csp_violations(parse_csp(good)) == []
    assert csp_violations(parse_csp(good.replace(" 'wasm-unsafe-eval'", ""))), "缺 wasm-unsafe-eval 必須擋"
    assert csp_violations(parse_csp(good.replace("'wasm-unsafe-eval'", "'unsafe-eval'"))), "換成 unsafe-eval 必須擋"
    both = good.replace("'wasm-unsafe-eval'", "'wasm-unsafe-eval' 'unsafe-eval'")
    assert csp_violations(parse_csp(both)), "兩個都有時 unsafe-eval 必須擋"
    assert csp_violations(parse_csp(good + "; connect-src 'unsafe-eval'")), "其他指令夾帶 unsafe-eval 也要擋"
    assert csp_violations(parse_csp("default-src 'self' 'wasm-unsafe-eval'")), "沒有 script-src 必須擋（不能靠 default-src）"
    # 'wasm-unsafe-eval' 不是 'unsafe-eval'：不能用子字串比對誤擋。
    assert JS_EVAL not in parse_csp(good)["script-src"]

    # 單一 rule 的取值錯誤。
    assert env_csp("x", [])[0] is None and env_csp("x", [])[1], "找不到前端 rule 必須失敗，不得當成通過"
    assert env_csp("x", [route(good, good)])[0] is None and env_csp("x", [route(good, good)])[1], "重複 CSP 必須失敗"
    ok_csp, ok_errs = env_csp("x", [route(good)])
    assert ok_csp is not None and ok_errs == []

    # 規則 3：兩區比對。順序不同算相同；少一個來源、少一個指令都要擋。
    reordered = parse_csp("frame-ancestors 'none'; worker-src blob: 'self'; script-src 'sha256-aaa' 'wasm-unsafe-eval' 'self'; default-src 'self'")
    assert diff_csp("a", parse_csp(good), "b", reordered) == []
    assert diff_csp("a", parse_csp(good), "b", parse_csp(good.replace(" 'sha256-aaa'", "")))
    assert diff_csp("a", parse_csp(good), "b", parse_csp(good + "; form-action 'self'"))
    assert diff_csp("a", parse_csp(good), "b", parse_csp(good.replace("worker-src 'self' blob:; ", "")))
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
