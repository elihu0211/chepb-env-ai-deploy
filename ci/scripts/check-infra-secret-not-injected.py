#!/usr/bin/env python3
"""
check-infra-secret-not-injected.py

不變式：沒有任何工作負載以 envFrom 整包注入 chepb-infra-secret。它放的是基礎設施憑證
（Keycloak 管理員、資料庫管理帳號、Valkey 密碼），應用不讀其中任何一鍵；envFrom 會把全部鍵
灌進每一個行程的環境。需要某一鍵的元件逐鍵用 env.valueFrom.secretKeyRef。

檢查對象是各 overlay 的渲染結果（含 kustomize replacements 複製出來的工作負載）與
scripts/ops/ 手動套用的 Job 範本（不經 kustomize）。

Usage (from repo root):
  python3 ci/scripts/check-infra-secret-not-injected.py
  python3 ci/scripts/check-infra-secret-not-injected.py --selftest

Dependencies: python3 + pyyaml + kubectl
"""
from __future__ import annotations

import sys
from collections.abc import Iterable
from typing import Any

import yaml
from _np_manifest_lib import (
    APP_OVERLAYS,
    INFRA_OVERLAYS,
    all_containers,
    kustomize_build,
    pod_template,
)
from _paths import REPO_ROOT

SCRIPT_NAME = "check-infra-secret-not-injected"
SECRET = "chepb-infra-secret"
JOB_TEMPLATE_DIR = REPO_ROOT / "scripts/ops"


def violations(docs: Iterable[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    for doc in docs:
        template = pod_template(doc)
        if template is None:
            continue
        workload = f"{doc.get('kind')}/{(doc.get('metadata') or {}).get('name', '?')}"
        for container in all_containers(template):
            for source in container.get("envFrom") or []:
                if (source.get("secretRef") or {}).get("name") == SECRET:
                    found.append(f"{workload} 容器 {container.get('name', '?')}")
    return found


def _sources() -> list[tuple[str, list[dict[str, Any]]]]:
    sources = [(o, kustomize_build(str(REPO_ROOT / o))) for o in APP_OVERLAYS + INFRA_OVERLAYS]
    for path in sorted(JOB_TEMPLATE_DIR.glob("*.yaml")):
        docs = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if isinstance(d, dict)]
        sources.append((str(path.relative_to(REPO_ROOT)), docs))
    return sources


def main() -> int:
    found: list[str] = []
    for label, docs in _sources():
        if not any(pod_template(d) for d in docs):
            print(f"[{SCRIPT_NAME}] ERROR: {label} 沒讀到任何工作負載，守門等於沒跑", file=sys.stderr)
            return 1
        found += [f"{label}: {item}" for item in violations(docs)]
    for item in found:
        print(f"[{SCRIPT_NAME}] ERROR: envFrom 注入了 {SECRET} — {item}", file=sys.stderr)
    if not found:
        print(f"[{SCRIPT_NAME}] OK")
    return 1 if found else 0


def _selftest() -> int:
    infra = {"secretRef": {"name": SECRET, "optional": True}}
    app = {"secretRef": {"name": "chepb-app-secret"}}
    keyed = {
        "name": "VALKEY_PASSWORD",
        "valueFrom": {"secretKeyRef": {"name": SECRET, "key": "VALKEY_PASSWORD"}},
    }

    def pod(**containers: list[dict[str, Any]]) -> dict[str, Any]:
        return {"spec": containers}

    def deployment(spec: dict[str, Any]) -> dict[str, Any]:
        return {"kind": "Deployment", "metadata": {"name": "d"}, "spec": {"template": spec}}

    def cronjob(spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "kind": "CronJob",
            "metadata": {"name": "c"},
            "spec": {"jobTemplate": {"spec": {"template": spec}}},
        }

    assert violations([deployment(pod(containers=[{"name": "a", "envFrom": [app, infra]}]))])
    assert violations([deployment(pod(initContainers=[{"name": "i", "envFrom": [infra]}]))])
    assert violations([cronjob(pod(containers=[{"name": "a", "envFrom": [infra]}]))])
    assert not violations([deployment(pod(containers=[{"name": "a", "envFrom": [app]}]))])
    assert not violations([deployment(pod(containers=[{"name": "a", "env": [keyed]}]))])
    assert not violations([{"kind": "ConfigMap", "metadata": {"name": "m"}}])
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv[1:] else main())
