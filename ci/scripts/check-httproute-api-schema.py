#!/usr/bin/env python3
"""
check-httproute-api-schema.py

不變式：沒有任何 HTTPRoute 把後端的 OpenAPI 規格或互動文件（/openapi.json、/docs、/redoc）公開出去。
正式區由應用在 production 環境關閉；其他環境靠 Gateway 不開這條路。前端型別從版控內的規格檔生成，
不需要線上端點。確有掃描工具要讀時，改這支守門並寫明誰在用。

Usage (from repo root):
  python3 ci/scripts/check-httproute-api-schema.py [<repo-root>]
  python3 ci/scripts/check-httproute-api-schema.py --selftest

Dependencies: python3 + pyyaml
"""
from __future__ import annotations

import sys
from typing import Any

from _np_manifest_lib import load_all_docs
from _paths import MANIFEST_DIRS

SCRIPT_NAME = "check-httproute-api-schema"

# 後端提供這些端點的路徑；改寫目標落在這裡就是公開。
BACKEND_PATHS = frozenset({"/openapi.json", "/docs", "/redoc"})


def violations(docs: list[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    for doc in docs:
        if doc.get("kind") != "HTTPRoute":
            continue
        meta = doc.get("metadata") or {}
        route = f"{meta.get('namespace', '?')}/{meta.get('name', '?')}"
        for rule in (doc.get("spec") or {}).get("rules") or []:
            for match in rule.get("matches") or []:
                value = (match.get("path") or {}).get("value", "")
                if value.rstrip("/").endswith("/openapi.json"):
                    found.append(f"{route}: 比對路徑 {value}")
            for flt in rule.get("filters") or []:
                path = (flt.get("urlRewrite") or {}).get("path") or {}
                target = path.get("replaceFullPath") or path.get("replacePrefixMatch") or ""
                if target.rstrip("/") in BACKEND_PATHS:
                    found.append(f"{route}: 改寫到 {target}")
    return found


def main(root: str) -> int:
    docs = load_all_docs(root, MANIFEST_DIRS)
    if not any(d.get("kind") == "HTTPRoute" for d in docs):
        print(f"[{SCRIPT_NAME}] ERROR: 沒讀到任何 HTTPRoute，守門等於沒跑", file=sys.stderr)
        return 1
    found = violations(docs)
    for item in found:
        print(f"[{SCRIPT_NAME}] ERROR: 公開了 API 規格或文件 — {item}", file=sys.stderr)
    if not found:
        print(f"[{SCRIPT_NAME}] OK")
    return 1 if found else 0


def _selftest() -> int:
    def route(rule: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"kind": "HTTPRoute", "metadata": {"name": "r"}, "spec": {"rules": [rule]}}]

    def match(value: str) -> dict[str, Any]:
        return {"matches": [{"path": {"type": "Exact", "value": value}}]}

    def rewrite(kind: str, target: str) -> dict[str, Any]:
        return {"filters": [{"type": "URLRewrite", "urlRewrite": {"path": {kind: target}}}]}

    assert violations(route(match("/api/openapi.json")))
    assert violations(route(rewrite("replaceFullPath", "/openapi.json")))
    assert violations(route(rewrite("replacePrefixMatch", "/docs/")))
    assert not violations(route(match("/api")))
    assert not violations(route(match("/api/v1/documents")))
    assert not violations(route(rewrite("replaceFullPath", "/api/v1/docs-list")))
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    sys.exit(_selftest() if "--selftest" in args else main(args[0] if args else "."))
