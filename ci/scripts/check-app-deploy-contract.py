#!/usr/bin/env python3
"""
check-app-deploy-contract.py

驗證部署清單滿足應用側發布的契約（backend/deploy-contract.json）。

契約由應用側從程式／Dockerfile 推導（backend/scripts/generate_deploy_contract.py），這裡只讀契約、
不讀任何應用原始碼：部署倉拆出後，契約是隨應用 release 發布的 artifact，用 CHEPB_APP_CONTRACT 指向它。

目前涵蓋：
  - 排空預算：preStop sleep + workers-kill-timeout < terminationGracePeriodSeconds（留時間讓 granian
    自己收尾，而不是整個容器被 kubelet SIGKILL）。
  - KEDA：ScaledObject 閾值 == 每 Pod 閘門容量 × 目標使用率；查詢只指向 active backend 且含兩個飽和訊號。

Usage（從倉庫根）：
  python3 infra/ci/scripts/check-app-deploy-contract.py
  python3 infra/ci/scripts/check-app-deploy-contract.py --selftest

Exit 0: 清單滿足契約。Exit 1: 有違反。
Dependencies: python3 + pyyaml
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import yaml
from _paths import K8S, REPO_ROOT

SCRIPT_NAME = "check-app-deploy-contract"
DEFAULT_CONTRACT = REPO_ROOT / "backend" / "deploy-contract.json"
SUPPORTED_SCHEMA = 1

BACKEND_DEPLOYMENT = K8S / "apps" / "components" / "plain-deployment-backend" / "deployment.yaml"
BACKEND_SCALEDOBJECT = K8S / "apps" / "base" / "backend" / "scaledobject.yaml"


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def _load_yaml(path: Path) -> list[Any]:
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if isinstance(d, dict)]


def _backend_pod_spec(docs: list[Any]) -> dict[str, Any]:
    for doc in docs:
        if doc.get("kind") == "Deployment":
            return doc["spec"]["template"]["spec"]
    raise ValueError("找不到 backend Deployment")


def _pre_stop_sleep_seconds(pod_spec: dict[str, Any]) -> int:
    container = next(c for c in pod_spec["containers"] if c["name"] == "backend")
    command = container["lifecycle"]["preStop"]["exec"]["command"]
    match = re.search(r"time\.sleep\((\d+)\)", " ".join(command))
    if not match:
        raise ValueError(f"preStop 不是預期的 sleep 形式：{command}")
    return int(match.group(1))


def check_shutdown(contract: dict[str, Any], pod_spec: dict[str, Any]) -> list[str]:
    shutdown = contract["backend"]["shutdown"]
    grace = pod_spec["terminationGracePeriodSeconds"]
    used = _pre_stop_sleep_seconds(pod_spec) + shutdown["workers_kill_timeout_s"]
    if used >= grace:
        return [
            f"preStop + kill-timeout = {used}s 沒有小於 terminationGracePeriodSeconds {grace}s："
            "kubelet 會在 granian 自己收尾之前 SIGKILL 整個容器"
        ]
    return []


def check_autoscaling(contract: dict[str, Any], scaledobject: dict[str, Any]) -> list[str]:
    auto = contract["backend"]["autoscaling"]
    errors: list[str] = []
    triggers = scaledobject["spec"]["triggers"]
    if len(triggers) != 1:
        return [f"ScaledObject 應剛好一個 trigger，實際 {len(triggers)}"]
    meta = triggers[0]["metadata"]
    if float(meta["threshold"]) != float(auto["expected_threshold"]):
        errors.append(
            f"ScaledObject threshold {meta['threshold']} != 契約推導值 {auto['expected_threshold']}"
            f"（每 Pod 閘門容量 {auto['pod_gate_capacity']} × 目標使用率 {auto['target_utilization']}）"
        )
    query = meta["query"]
    job_selector = f'job="{auto["query_job_label"]}"'
    if job_selector not in query:
        errors.append(f"ScaledObject 查詢缺 {job_selector}（controller 也輸出 in_flight，不能混進來）")
    errors.extend(f"ScaledObject 查詢缺訊號 {m}" for m in auto["query_metrics"] if m not in query)
    return errors


def run(contract: dict[str, Any], root: Path) -> list[str]:
    if contract.get("schema_version") != SUPPORTED_SCHEMA:
        return [f"契約 schema_version {contract.get('schema_version')} 不是本腳本支援的 {SUPPORTED_SCHEMA}"]
    errors = check_shutdown(contract, _backend_pod_spec(_load_yaml(root / BACKEND_DEPLOYMENT)))
    scaledobject = next(d for d in _load_yaml(root / BACKEND_SCALEDOBJECT) if d.get("kind") == "ScaledObject")
    errors.extend(check_autoscaling(contract, scaledobject))
    return errors


def main() -> int:
    contract_path = Path(os.environ.get("CHEPB_APP_CONTRACT") or DEFAULT_CONTRACT)
    if not contract_path.is_file():
        info(f"ERROR: 找不到契約 {contract_path}")
        return 1
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    errors = run(contract, Path.cwd())
    for err in errors:
        info(f"ERROR: {err}")
    if errors:
        return 1
    info("Deployment manifests satisfy the application contract. ✓")
    return 0


def _selftest() -> int:
    contract = {
        "schema_version": 1,
        "backend": {
            "shutdown": {"workers_kill_timeout_s": 340, "max_upload_seconds": 316},
            "autoscaling": {
                "pod_gate_capacity": 8,
                "target_utilization": 0.5,
                "expected_threshold": 4.0,
                "query_job_label": "chepb-backend-active",
                "query_metrics": ["a_metric", "b_metric"],
            },
        },
    }

    def pod(grace: int, sleep: int = 5) -> dict[str, Any]:
        cmd = ["python", "-c", f"import time; time.sleep({sleep})"]
        return {
            "terminationGracePeriodSeconds": grace,
            "containers": [{"name": "backend", "lifecycle": {"preStop": {"exec": {"command": cmd}}}}],
        }

    assert check_shutdown(contract, pod(grace=360)) == []
    assert check_shutdown(contract, pod(grace=345)), "preStop 5 + 340 = 345 不小於 345 必須擋"

    def so(threshold: str, query: str) -> dict[str, Any]:
        return {"spec": {"triggers": [{"metadata": {"threshold": threshold, "query": query}}]}}

    good_q = 'sum(a_metric{job="chepb-backend-active"}) + sum(b_metric{job="chepb-backend-active"})'
    assert check_autoscaling(contract, so("4", good_q)) == []
    assert check_autoscaling(contract, so("5", good_q)), "閾值不符必須擋"
    assert check_autoscaling(contract, so("4", good_q.replace("chepb-backend-active", "x"))), "缺 job 必須擋"
    assert check_autoscaling(contract, so("4", 'a_metric{job="chepb-backend-active"}')), "缺訊號必須擋"
    assert run({**contract, "schema_version": 2}, Path.cwd()), "未知 schema 版本必須擋"
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    sys.exit(main())
