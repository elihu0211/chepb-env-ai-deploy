#!/usr/bin/env python3
"""
check-app-deploy-contract.py

驗證部署清單滿足應用側發布的契約。

契約由應用側從程式／Dockerfile 推導，隨 backend 映像的 OCI label 發布（見 _app_contract.py）。
這裡只讀契約、不讀任何應用原始碼；_app_contract.CONTRACT_OVERLAYS 的每個 overlay 各驗它 `images:` 引用的那張映像的契約。

目前涵蓋：
  - 上傳上限：閘道 ClientSettingsPolicy 的 body.maxSize == 契約的單檔上限。
  - embedding：Deployment 注入的 EMBEDDING_*／RERANKER_* 都有對應設定欄位（否則永遠不生效）。
  - 告警：chepb-alerts 引用的自家指標都在契約的 exported 清單內（否則永遠不會觸發）；
    另守 node disk 告警不寫死 mountpoint="/"。
  - 設定：llm-config.env 含契約要求的 key=value。
  - 指標：backend Deployment 掛了 PROMETHEUS_MULTIPROC_DIR 目錄，且是 emptyDir。
  - 本機同步：`.env` 同步腳本向叢集讀的每個 Secret key／ConfigMap key，清單裡都有宣告
    （SealedSecret 的 encryptedData、kustomize 的 configMapGenerator／ConfigMap、CNPG Cluster）。
  - 資料庫映像：Postgres Cluster 的 imageName == 應用測試所用的映像（CI 與正式區不得分岔）；
    只對 staging overlay 實檢，理由見 POSTGRES_IMAGE_OVERLAYS。
  - 排空預算：preStop sleep + workers-kill-timeout < terminationGracePeriodSeconds（留時間讓 granian
    自己收尾，而不是整個容器被 kubelet SIGKILL）。
  - KEDA：ScaledObject 閾值 == 每 Pod 閘門容量 × 目標使用率；查詢只指向 active backend 且含兩個飽和訊號。
  - CLI：清單裡 `python -m chepb.cli.<模組>` 指名的每個模組都在契約的 backend.cli_modules 內
    （否則 Job／CronJob 一啟動就 ModuleNotFoundError）。

Usage（從倉庫根）：
  python3 ci/scripts/check-app-deploy-contract.py
  python3 ci/scripts/check-app-deploy-contract.py --selftest

Exit 0: 清單滿足契約。Exit 1: 有違反。
Dependencies: python3 + pyyaml；registry 認證見 _app_contract.py
"""
from __future__ import annotations

import functools
import re
import sys
from pathlib import Path
from typing import Any

import yaml
import _app_contract
import _cutover

SCRIPT_NAME = "check-app-deploy-contract"
SUPPORTED_SCHEMA = _app_contract.SUPPORTED_SCHEMA

BACKEND_DEPLOYMENT = Path("apps") / "components" / "plain-deployment-backend" / "deployment.yaml"
BACKEND_SCALEDOBJECT = Path("apps") / "base" / "backend" / "scaledobject.yaml"
EMBEDDING_DEPLOYMENT = Path("apps") / "base" / "embedding" / "deployment.yaml"
ALERT_RULES = Path("apps") / "base" / "alerts" / "chepb-alerts.yaml"
LLM_CONFIG_ENV = Path("apps") / "base" / "backend" / "llm-config.env"
OVERLAYS = Path("apps") / "overlays"
STAGING_SEALED = OVERLAYS / "staging" / "sealed-secrets"
CONFIGMAP_KUSTOMIZE_DIRS = (Path("apps") / "base" / "backend", OVERLAYS / "staging")
INFRASTRUCTURE = Path("infrastructure")
POSTGRES_CLUSTER = INFRASTRUCTURE / "base" / "cnpg-core" / "cluster-postgres.yaml"
# 清單指名的 CLI 模組只對這些 overlay 實檢（見 docs/decisions.md D8）。清單 base 兩區共用，staging 驗的就是同一批
# CLI 名稱（掃的是 apps/ 全部 yaml，含 prod 專屬檔）。prod 不實檢，理由同 POSTGRES_IMAGE_OVERLAYS：prod 追 tag，
# main 上新增的 CronJob 要等下一次晉升才進 prod，而晉升同時把 prod 的 backend 改成 staging 當下的那張；拿 main 的清單
# 去比 prod 目前（舊）映像的契約，新增 CLI 時必紅，而 promote-prod 又 needs: validate——prod 要晉升才有新模組、
# 晉升要 validate 綠，死鎖。prod 將要跑的組合是「main 的清單 ＋ staging 的 backend」，staging 的比對已涵蓋它。
CLI_MODULES_REQUIRED_OVERLAYS = ("apps/overlays/staging",)
# 資料庫映像一致性只對這些 overlay 實檢。Cluster 的 imageName 寫在兩區共用的 base，prod 追 tag：
# main 上的 base 要等下一次晉升才進 prod，而晉升同時把 prod 的 backend 改成 staging 當下的那張。
# 所以 prod 將要跑的組合是「main 的 base ＋ staging 的 backend」，與 staging 的契約比對就涵蓋了它；
# 拿 main 的 base 去比 prod 目前（舊）backend 的契約，只在兩區穩態相同時成立。換 Postgres 映像時
# 兩區的 backend 契約必然有一段不同（staging 已是新映像、prod 還沒晉升），若 prod 也實檢，
# 就沒有任何順序能讓 base 同時等於兩邊：app 倉先改 → staging 紅；base 先改 → 兩邊紅；晉升也會被擋。
POSTGRES_IMAGE_OVERLAYS = ("apps/overlays/staging",)
_CLI_REF = re.compile(r"chepb\.cli\.([A-Za-z_][A-Za-z0-9_]*)")
APPS = Path("apps")
# CNPG 依 Cluster 自動產生的 `<cluster>-app` Secret，不經 SealedSecret；改驗 Cluster 有宣告。
CNPG_APP_SECRETS = {"chepb-postgres-app": "chepb-postgres"}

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


def referenced_cli_modules(root: Path) -> dict[str, set[str]]:
    """{CLI 模組名: {引用它的清單檔}}，掃 apps/ 底下所有 yaml（command、args、腳本區塊）。"""
    found: dict[str, set[str]] = {}
    for path in sorted((root / APPS).rglob("*.yaml")):
        for name in _CLI_REF.findall(path.read_text(encoding="utf-8")):
            found.setdefault(name, set()).add(path.name)
    return found


def check_cli_modules(contract: dict[str, Any], referenced: dict[str, set[str]], *, required: bool) -> list[str]:
    if not required:
        info("略過 CLI 存在檢查（本 overlay 不在 CLI_MODULES_REQUIRED_OVERLAYS：新增的 CLI 要等晉升才進這個 overlay 的映像）")
        return []
    modules = contract.get("backend", {}).get("cli_modules")
    if modules is None:
        return ["契約沒有 backend.cli_modules（映像早於該欄位，或應用側漏掉）：無法驗清單指名的 CLI 存在"]
    if not referenced:
        return ["清單裡找不到任何 chepb.cli.* 引用：守門空轉，掃描路徑或樣式壞了"]
    known = set(modules)
    return [
        f"{', '.join(sorted(files))} 指名 chepb.cli.{name}，但映像沒有這個模組（pod 會 ModuleNotFoundError）"
        for name, files in sorted(referenced.items())
        if name not in known
    ]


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


def check_postgres_image(contract: dict[str, Any], cluster_text: str) -> list[str]:
    expected = contract["backend"]["tested_postgres_image"]
    match = re.search(r"(?m)^\s*imageName:[ \t]+(\S+)", cluster_text)
    if not match:
        return ["Postgres Cluster 找不到 imageName（欄位改名或格式變動？）"]
    if match.group(1) != expected:
        return [
            f"Postgres Cluster 的 imageName {match.group(1)} != 應用測試所用的映像 {expected}。"
            "兩處必須是同一張；Renovate 會一起升級，手動升級時連同應用契約一起改"
        ]
    return []


def sealed_secret_keys(root: Path) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for path in sorted((root / STAGING_SEALED).glob("*.yaml")):
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if not doc or doc.get("kind") != "SealedSecret":
                continue
            name = ((doc["spec"].get("template") or {}).get("metadata") or {}).get("name") or doc["metadata"]["name"]
            out.setdefault(name, set()).update(doc["spec"].get("encryptedData") or {})
    return out


# 頂層 `kind: Cluster`。infrastructure/ 底下有近 1 MB 的 CRD 檔（頂層 kind 是 CustomResourceDefinition，
# `kind: Cluster` 只以縮排形式出現在 spec.names），先以文字預篩再解析，判準仍由 YAML 結構決定。
_TOP_LEVEL_CLUSTER_KIND = re.compile(r"^kind:\s*Cluster\s*$", re.MULTILINE)


def cnpg_cluster_names(root: Path) -> set[str]:
    names: set[str] = set()
    for path in (root / INFRASTRUCTURE).rglob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        if not _TOP_LEVEL_CLUSTER_KIND.search(text):
            continue
        for doc in yaml.safe_load_all(text):
            if doc and doc.get("kind") == "Cluster" and str(doc.get("apiVersion", "")).startswith("postgresql.cnpg.io"):
                names.add(doc["metadata"]["name"])
    return names


def configmap_keys(root: Path, name: str) -> set[str]:
    """configMapGenerator（envs／literals）與 resources 內 ConfigMap 的 data，兩種寫法都認。"""
    keys: set[str] = set()
    for rel in CONFIGMAP_KUSTOMIZE_DIRS:
        kdir = root / rel
        kust = yaml.safe_load((kdir / "kustomization.yaml").read_text(encoding="utf-8")) or {}
        for gen in kust.get("configMapGenerator") or []:
            if gen.get("name") != name:
                continue
            for env_file in gen.get("envs") or []:
                for line in (kdir / env_file).read_text(encoding="utf-8").splitlines():
                    m = re.match(r"^\s*([A-Za-z0-9_]+)=", line)
                    if m:
                        keys.add(m.group(1))
            keys.update(lit.split("=", 1)[0] for lit in gen.get("literals") or [])
        for res in kust.get("resources") or []:
            path = kdir / res
            if not (path.is_file() and path.suffix in {".yaml", ".yml"}):
                continue
            for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
                if doc and doc.get("kind") == "ConfigMap" and doc["metadata"]["name"] == name:
                    keys.update(doc.get("data") or {})
    return keys


def check_env_sync_sources(
    contract: dict[str, Any],
    sealed: dict[str, set[str]],
    cnpg: set[str],
    configmap_keys_of: Any,
) -> list[str]:
    sources = contract["backend"]["env_sync_sources"]
    if not sources or not sealed or not cnpg:
        return ["env_sync_sources 為空，或清單裡讀不到任何 SealedSecret／CNPG Cluster：守門會空轉"]
    problems: list[str] = []
    for key, src in sorted(sources.items()):
        kind, name, field = src["kind"], src["name"], src["field"]
        if kind == "secret" and name in CNPG_APP_SECRETS:
            if CNPG_APP_SECRETS[name] not in cnpg:
                problems.append(f"{key}: CNPG Cluster {CNPG_APP_SECRETS[name]} 未宣告")
        elif kind == "secret":
            if field not in sealed.get(name, set()):
                problems.append(f"{key}: SealedSecret {name} 沒有 {field}")
        elif kind == "configmap":
            if field not in configmap_keys_of(name):
                problems.append(f"{key}: ConfigMap {name} 的 kustomize 來源沒有 {field}")
        else:
            problems.append(f"{key}: 未知來源種類 {kind}")
    return problems


def requires_postgres_image_check(overlay: str) -> bool:
    return overlay in POSTGRES_IMAGE_OVERLAYS


def run(
    contract: dict[str, Any], root: Path, *, cli_modules_required: bool = True, postgres_image_required: bool = True
) -> list[str]:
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
    errors.extend(check_cli_modules(contract, referenced_cli_modules(root), required=cli_modules_required))
    llm_lines = (root / LLM_CONFIG_ENV).read_text(encoding="utf-8").splitlines()
    errors.extend(check_required_config_env(contract, llm_lines))
    errors.extend(check_metrics_mount(contract, _backend_pod_spec(_load_yaml(root / BACKEND_DEPLOYMENT))))
    if postgres_image_required:
        errors.extend(check_postgres_image(contract, (root / POSTGRES_CLUSTER).read_text(encoding="utf-8")))
    errors.extend(
        check_env_sync_sources(
            contract,
            sealed_secret_keys(root),
            cnpg_cluster_names(root),
            functools.cache(lambda name: configmap_keys(root, name)),
        )
    )
    return errors


def main() -> int:
    failed = False
    checked = 0
    for overlay in _app_contract.CONTRACT_OVERLAYS:
        try:
            # 切換期間（_cutover.py）：backend 映像還在舊 registry 的 overlay（prod）明示略過，其餘照驗。
            skip = _cutover.legacy_registry_skip(overlay)
            if skip:
                _cutover.warn(SCRIPT_NAME, skip)
                continue
            image, contract = _app_contract.load(overlay)
        except _app_contract.ContractError as exc:
            info(f"ERROR: {overlay}: {exc}")
            failed = True
            continue
        checked += 1
        errors = run(
            contract,
            Path.cwd(),
            cli_modules_required=overlay in CLI_MODULES_REQUIRED_OVERLAYS,
            postgres_image_required=requires_postgres_image_check(overlay),
        )
        for err in errors:
            info(f"ERROR: {overlay}（契約來自 {image}）: {err}")
        if errors:
            failed = True
        else:
            info(f"{overlay}: manifests satisfy the contract of {image} ✓")
    if not checked and not failed:
        info("ERROR: 沒有任何 overlay 實際驗了契約（全被略過等於沒有在驗）")
        return 1
    return 1 if failed else 0


def _selftest() -> int:
    contract = {
        "schema_version": 1,
        "embedding": {"env_keys": ["EMBEDDING_MAX_BATCH", "RERANKER_ONNX_DIR"]},
        "backend": {
            "env_sync_sources": {
                "A": {"kind": "secret", "name": "app-secret", "field": "K1"},
                "B": {"kind": "configmap", "name": "llm-cm", "field": "M1"},
                "C": {"kind": "secret", "name": "chepb-postgres-app", "field": "password"},
            },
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

    cli_contract = {"backend": {"cli_modules": ["run_x", "sync_y"]}}
    assert check_cli_modules(cli_contract, {"run_x": {"a.yaml"}, "sync_y": {"b.yaml"}}, required=True) == []
    assert check_cli_modules(cli_contract, {"run_x": {"a.yaml"}, "gone": {"c.yaml"}}, required=True), "映像沒有的模組必須擋"
    assert check_cli_modules({"backend": {}}, {"run_x": {"a.yaml"}}, required=True), "必填 overlay 缺欄位必須擋"
    assert check_cli_modules({"backend": {}}, {"run_x": {"a.yaml"}}, required=False) == [], "非必填 overlay 缺欄位只略過"
    assert check_cli_modules(cli_contract, {"gone": {"c.yaml"}}, required=False) == [], (
        "非必填 overlay（prod）即使映像還沒有新模組也只略過：prod 要等晉升才拿到新映像，而晉升需要 validate 綠"
    )
    assert check_cli_modules(cli_contract, {}, required=True), "掃不到任何引用時守門空轉必須擋"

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

    image = "ghcr.io/cloudnative-pg/postgis:18.6-3.6.4-system-bookworm@sha256:" + "a" * 64
    pg_contract = {"backend": {"tested_postgres_image": image}}
    assert check_postgres_image(pg_contract, f"spec:\n  imageName: {image}\n") == []
    assert check_postgres_image(pg_contract, f"spec:\n  imageName: {image.replace('18.6', '18.7')}\n"), "映像分岔必須擋"
    assert check_postgres_image(pg_contract, "# imageName 只在註解\nspec: {}\n"), "找不到欄位必須擋（不能靜默略過）"
    assert requires_postgres_image_check("apps/overlays/staging"), "staging 必須實檢資料庫映像"
    assert not requires_postgres_image_check("apps/overlays/prod"), "prod 不實檢：晉升前 base 與 prod 舊 backend 的契約本來就會不同"
    sealed = {"app-secret": {"K1", "K2"}}
    cm = {"llm-cm": {"M1"}}.get
    assert check_env_sync_sources(contract, sealed, {"chepb-postgres"}, lambda n: cm(n, set())) == []
    assert check_env_sync_sources(contract, {"app-secret": {"K2"}}, {"chepb-postgres"}, lambda n: cm(n, set())), (
        "SealedSecret 缺 key 必須擋"
    )
    assert check_env_sync_sources(contract, {"other": {"K1"}}, {"chepb-postgres"}, lambda n: cm(n, set())), (
        "缺 SealedSecret 必須擋"
    )
    assert check_env_sync_sources(contract, sealed, {"chepb-postgres"}, lambda _n: set()), "缺 ConfigMap key 必須擋"
    assert check_env_sync_sources(contract, sealed, {"other"}, lambda n: cm(n, set())), "缺 CNPG Cluster 必須擋"
    assert check_env_sync_sources(contract, {}, set(), lambda _n: set()), "讀不到任何清單時守門空轉必須擋"
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    sys.exit(main())
