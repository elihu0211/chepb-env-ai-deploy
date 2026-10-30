#!/usr/bin/env python3
"""
check-app-deploy-contract.py

驗證部署清單滿足應用側發布的契約（backend/deploy-contract.json）。

契約由應用側從程式／Dockerfile 推導（backend/scripts/generate_deploy_contract.py），這裡只讀契約、
不讀任何應用原始碼：部署倉拆出後，契約是隨應用 release 發布的 artifact，用 CHEPB_APP_CONTRACT 指向它。

目前涵蓋：
  - 上傳上限：閘道 ClientSettingsPolicy 的 body.maxSize == 契約的單檔上限。
  - embedding：Deployment 注入的 EMBEDDING_*／RERANKER_* 都有對應設定欄位（否則永遠不生效）。
  - 告警：chepb-alerts 引用的自家指標都在契約的 exported 清單內（否則永遠不會觸發）；
    另守 node disk 告警不寫死 mountpoint="/"。
  - 設定：llm-config.env 含契約要求的 key=value。
  - 指標：backend Deployment 掛了 PROMETHEUS_MULTIPROC_DIR 目錄，且是 emptyDir。
  - 發布：ArgoCD ApplicationSet 追的 ref == 應用發布環境指標的 tag。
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
EMBEDDING_DEPLOYMENT = K8S / "apps" / "base" / "embedding" / "deployment.yaml"
ALERT_RULES = K8S / "apps" / "base" / "alerts" / "chepb-alerts.yaml"
LLM_CONFIG_ENV = K8S / "apps" / "base" / "backend" / "llm-config.env"
APPSET = K8S / "argocd" / "appset-chepb-apps.yaml"
OVERLAYS = K8S / "apps" / "overlays"

_UNITS = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "K": 10**3, "M": 10**6, "G": 10**9, "k": 10**3, "m": 2**20}
# 本專案自己輸出的指標前綴；外部 exporter 的指標名不在契約內。
_OWNED_PREFIXES = ("chepb_",)
# /metrics 上比定義端多出來的後綴：Counter 的 `_total`、Histogram 的 `_bucket`／`_count`／`_sum`。
_EXPOSITION_SUFFIXES = ("_total", "_bucket", "_count", "_sum")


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


def _bytes_of(quantity: str) -> int:
    """k8s 容量字串（8Gi）與 nginx 大小字串（512m）轉 bytes。nginx 的 m 是 MiB，k8s 的 M 是 10^6。"""
    match = re.fullmatch(r"(\d+)([A-Za-z]*)", quantity.strip())
    if not match:
        raise ValueError(f"看不懂的容量：{quantity!r}")
    number, unit = int(match.group(1)), match.group(2)
    return number * (_UNITS[unit] if unit else 1)


def check_upload_limits(contract: dict[str, Any], policies: dict[str, int]) -> list[str]:
    """policies：路徑 -> 該閘道政策的 maxSize（bytes）。

    較小者即實際生效的上限，任何一處不同都會讓使用者碰到不明原因的失敗。
    """
    expected = contract["backend"]["upload"]["max_bytes"]
    if len(policies) < 2:
        return [f"預期每條上傳路由各有一個 ClientSettingsPolicy（>= 2），只找到 {len(policies)}：守門會空轉"]
    return [
        f"{path} maxSize={size} 與後端單檔上限 {expected} 不一致"
        for path, size in sorted(policies.items())
        if size != expected
    ]


def _gateway_policies(root: Path) -> dict[str, int]:
    found: dict[str, int] = {}
    for path in sorted((root / OVERLAYS).glob("*/gateway/clientsettingspolicy-*.yaml")):
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            max_size = ((doc or {}).get("spec") or {}).get("body", {}).get("maxSize")
            if max_size:
                found[str(path.relative_to(root))] = _bytes_of(max_size)
    return found


def check_embedding_env(contract: dict[str, Any], deployment_text: str) -> list[str]:
    injected = set(re.findall(r"-\s+name:\s+((?:EMBEDDING|RERANKER)_[A-Z_]+)", deployment_text))
    if not injected:
        return ["embedding Deployment 沒有任何 EMBEDDING_*／RERANKER_* env：守門會空轉"]
    unknown = injected - set(contract["embedding"]["env_keys"])
    return [f"embedding Deployment 注入了沒有對應設定欄位的 env（永遠不生效）：{sorted(unknown)}"] if unknown else []


def _owned_metric_names(expr: str) -> set[str]:
    names = set(re.findall(r"\b[a-z_][a-z0-9_]*\b", expr))
    return {n for n in names if n.startswith(_OWNED_PREFIXES)}


def check_alert_metrics(contract: dict[str, Any], rules: dict[str, Any]) -> list[str]:
    exported = set(contract["backend"]["metrics"]["exported"])
    missing: list[str] = []
    for group in rules["spec"]["groups"]:
        for rule in group["rules"]:
            if "alert" not in rule:
                continue
            for metric in sorted(_owned_metric_names(rule["expr"])):
                bases = {metric.removesuffix(suffix) for suffix in _EXPOSITION_SUFFIXES} | {metric}
                if not bases & exported:
                    missing.append(f"{rule['alert']} 引用了沒有人輸出的指標 {metric}（永遠不會觸發）")
    return missing


def check_alert_hygiene(rules: dict[str, Any]) -> list[str]:
    """與契約無關、只關於告警清單本身的不變量（原在後端測試，與應用無關故搬來）。"""
    exprs = {r["alert"]: r["expr"] for g in rules["spec"]["groups"] for r in g["rules"] if "alert" in r}
    errors: list[str] = []
    # 事故當下滿的是 /data 而不是 /；寫死 mountpoint="/" 會讓告警正確地保持沉默。
    errors.extend(
        f'{a} 不可寫死 mountpoint="/"'
        for a in ("NodeDiskSpaceFillingUp", "NodeDiskSpaceCritical")
        if 'mountpoint="/"' in exprs.get(a, "")
    )
    return errors


def check_required_config_env(contract: dict[str, Any], env_lines: list[str]) -> list[str]:
    lines = {line.strip() for line in env_lines}
    return [
        f"llm-config.env 缺 {key}={value}"
        for key, value in contract["backend"]["required_config_env"].items()
        if f"{key}={value}" not in lines
    ]


def check_metrics_mount(contract: dict[str, Any], pod_spec: dict[str, Any]) -> list[str]:
    path = contract["backend"]["metrics"]["multiproc_dir"]
    backend = next(c for c in pod_spec["containers"] if c["name"] == "backend")
    mount = next((m for m in backend.get("volumeMounts", []) if m["mountPath"] == path), None)
    if not mount:
        return [f"backend Deployment 沒有掛 {path}；readOnlyRootFilesystem 下 worker 寫不了指標檔"]
    volume = next((v for v in pod_spec.get("volumes", []) if v["name"] == mount["name"]), {})
    return [] if "emptyDir" in volume else [f"{path} 的 volume 不是 emptyDir：{volume}"]


def check_env_tag_ref(contract: dict[str, Any], appset: dict[str, Any]) -> list[str]:
    expected = contract["release"]["env_tag_ref_template"].replace("{env}", "{{.env}}")
    actual = appset["spec"]["template"]["spec"]["source"]["targetRevision"]
    return [] if actual == expected else [f"ArgoCD 追的 ref {actual!r} != 應用發布的環境指標 {expected!r}"]


def run(contract: dict[str, Any], root: Path) -> list[str]:
    if contract.get("schema_version") != SUPPORTED_SCHEMA:
        return [f"契約 schema_version {contract.get('schema_version')} 不是本腳本支援的 {SUPPORTED_SCHEMA}"]
    errors = check_shutdown(contract, _backend_pod_spec(_load_yaml(root / BACKEND_DEPLOYMENT)))
    scaledobject = next(d for d in _load_yaml(root / BACKEND_SCALEDOBJECT) if d.get("kind") == "ScaledObject")
    errors.extend(check_autoscaling(contract, scaledobject))
    errors.extend(check_upload_limits(contract, _gateway_policies(root)))
    errors.extend(check_embedding_env(contract, (root / EMBEDDING_DEPLOYMENT).read_text(encoding="utf-8")))
    alert_rules = yaml.safe_load((root / ALERT_RULES).read_text(encoding="utf-8"))
    errors.extend(check_alert_metrics(contract, alert_rules))
    errors.extend(check_alert_hygiene(alert_rules))
    llm_lines = (root / LLM_CONFIG_ENV).read_text(encoding="utf-8").splitlines()
    errors.extend(check_required_config_env(contract, llm_lines))
    errors.extend(check_metrics_mount(contract, _backend_pod_spec(_load_yaml(root / BACKEND_DEPLOYMENT))))
    errors.extend(check_env_tag_ref(contract, yaml.safe_load((root / APPSET).read_text(encoding="utf-8"))))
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
        "release": {"env_tag_ref_template": "refs/tags/deploy/{env}"},
        "embedding": {"env_keys": ["EMBEDDING_MAX_BATCH", "RERANKER_ONNX_DIR"]},
        "backend": {
            "upload": {"max_bytes": 536870912},
            "metrics": {"exported": ["chepb_known_metric"], "multiproc_dir": "/run/prom"},
            "required_config_env": {"LLM_VISION_MODEL": "vision"},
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

    assert _bytes_of("8Gi") == 8 * 2**30 and _bytes_of("512m") == 512 * 2**20 and _bytes_of("536870912") == 536870912
    ok_policies = {"a": 536870912, "b": 512 * 2**20}
    assert check_upload_limits(contract, ok_policies) == []
    assert check_upload_limits(contract, {"a": 536870912, "b": 100 * 2**20}), "較小的閘道上限必須擋"
    assert check_upload_limits(contract, {"a": 536870912}), "找不到足夠的政策時守門空轉必須擋"

    assert check_embedding_env(contract, "- name: EMBEDDING_MAX_BATCH\n- name: RERANKER_ONNX_DIR") == []
    assert check_embedding_env(contract, "- name: EMBEDDING_NOPE"), "沒有欄位的 env 必須擋"
    assert check_embedding_env(contract, "nothing"), "沒有任何 env 時守門空轉必須擋"

    def rules(expr: str) -> dict[str, Any]:
        return {"spec": {"groups": [{"rules": [{"alert": "A", "expr": expr}, {"record": "r", "expr": "chepb_x"}]}]}}

    assert check_alert_metrics(contract, rules("rate(chepb_known_metric_total[5m]) > 0 or node_cpu > 1")) == []
    assert check_alert_metrics(contract, rules("chepb_unknown_total > 0")), "沒人輸出的自家指標必須擋"

    assert check_alert_hygiene(rules("x")) == []
    bad_disk = {"spec": {"groups": [{"rules": [{"alert": "NodeDiskSpaceCritical", "expr": 'f{mountpoint="/"}'}]}]}}
    assert check_alert_hygiene(bad_disk), "寫死 mountpoint 必須擋"

    assert check_required_config_env(contract, ["A=b", " LLM_VISION_MODEL=vision "]) == []
    assert check_required_config_env(contract, ["LLM_VISION_MODEL=other"]), "值不符必須擋"

    mount_pod = {
        "containers": [{"name": "backend", "volumeMounts": [{"name": "m", "mountPath": "/run/prom"}]}],
        "volumes": [{"name": "m", "emptyDir": {}}],
    }
    assert check_metrics_mount(contract, mount_pod) == []
    assert check_metrics_mount(contract, {**mount_pod, "volumes": [{"name": "m", "persistentVolumeClaim": {}}]})
    assert check_metrics_mount(contract, {"containers": [{"name": "backend"}]}), "沒掛目錄必須擋"

    appset = {"spec": {"template": {"spec": {"source": {"targetRevision": "refs/tags/deploy/{{.env}}"}}}}}
    assert check_env_tag_ref(contract, appset) == []
    appset["spec"]["template"]["spec"]["source"]["targetRevision"] = "main"
    assert check_env_tag_ref(contract, appset), "追錯 ref 必須擋"
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    sys.exit(main())
