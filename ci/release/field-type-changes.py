#!/usr/bin/env python3
"""發版摘要的提示：比對兩份渲染結果，列出容器 env 欄位 `value`／`valueFrom` 型態改變的項目。

型態改變且該欄位過去曾被 Argo CD 以外的控制器寫過時，server-side apply 會讓兩者並存而同步失敗
（docs/promote-prod.md「欄位型態變更」）。CI 看不到 live，所以只列出提醒，不當成阻擋條件：結束碼恆為 0。

用法：field-type-changes.py <舊渲染.yaml> <新渲染.yaml>   → 每行一項 Markdown 清單；沒有就不輸出
  field-type-changes.py --selftest
"""

from __future__ import annotations

import sys

import yaml


def _pod_specs(doc: dict):
    spec = doc.get("spec") or {}
    for tpl in (spec.get("template"), (spec.get("jobTemplate") or {}).get("spec", {}).get("template")):
        if tpl:
            yield "", tpl.get("spec") or {}


def env_kinds(text: str) -> dict[tuple[str, str, str, str], str]:
    out = {}
    for doc in yaml.safe_load_all(text):
        if not isinstance(doc, dict):
            continue
        kind, name = doc.get("kind", ""), (doc.get("metadata") or {}).get("name", "")
        for _, pod in _pod_specs(doc):
            for key in ("containers", "initContainers"):
                for c in pod.get(key) or []:
                    for e in c.get("env") or []:
                        t = "valueFrom" if "valueFrom" in e else "value"
                        out[(kind, name, c.get("name", ""), e.get("name", ""))] = t
    return out


def changes(old: str, new: str) -> list[str]:
    o, n = env_kinds(old), env_kinds(new)
    return [
        f"- {k[0]}/{k[1]} 容器 {k[2]} 的 env {k[3]}：{o[k]} → {n[k]}"
        for k in sorted(o.keys() & n.keys())
        if o[k] != n[k]
    ]


def _selftest() -> int:
    def d(env):
        return yaml.dump({"kind": "Deployment", "metadata": {"name": "x"}, "spec": {"template": {"spec": {"containers": [{"name": "c", "env": env}]}}}})

    a = d([{"name": "A", "value": "6"}, {"name": "B", "value": "1"}])
    b = d([{"name": "A", "valueFrom": {"configMapKeyRef": {"name": "m", "key": "k"}}}, {"name": "B", "value": "2"}, {"name": "C", "value": "1"}])
    assert changes(a, b) == ["- Deployment/x 容器 c 的 env A：value → valueFrom"], changes(a, b)
    assert changes(a, a) == []
    print("[field-type-changes] selftest OK")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(_selftest())
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    print("\n".join(changes(open(sys.argv[1]).read(), open(sys.argv[2]).read())))
