#!/usr/bin/env python3
"""
check-golden-eval-derives-from-backend.py

golden eval 的一次性 Job 範本（CronJob chepb-run-golden-eval，infra/k8s/apps/components/
golden-eval）要跟 chepb-backend 用同一套設定跑：pod 標籤、主容器的 env／envFrom／
volumeMounts、這些掛載用到的 volumes 都在 overlay 以 kustomize replacements 從 chepb-backend
複製，只有 golden-eval-overrides.yaml 列的幾個值不同。本檢查 render 每個 app overlay，
驗證 CronJob 的這幾個欄位確實等於「chepb-backend 的值套上 overrides」。volumes 是逐項列名
複製的（後端其餘 volume 只給 init container 用），後端主容器新增掛載而 overlay 漏列時，
這裡會發現。

為什麼需要：replacements 必須寫在 overlay（component 的轉換在 overlay 自己的 patches 之前
執行，放在 component 會漏掉 overlay 對後端 env 的 patch），所以兩區各有一份相同的區塊。
少了其中一條、或有人在 overlay 另外 patch 了 CronJob 的 env，kustomize 照樣 build 成功，
Job 則會帶著不完整的設定跑。2026-09-11 prod 手動 apply 的那份複本就是這樣過期的：映像、
ConfigMap 名稱、網路標籤、Keycloak client 全部停在 staging 當天的樣子，沒有任何東西會發現。

Usage:
  python3 infra/delivery/scripts/check-golden-eval-derives-from-backend.py
  python3 infra/delivery/scripts/check-golden-eval-derives-from-backend.py --selftest
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from _np_manifest_lib import APP_OVERLAYS, kustomize_build
from _paths import REPO_ROOT

SCRIPT_NAME = "check-golden-eval-derives-from-backend"
OVERRIDES = REPO_ROOT / "infra/k8s/apps/components/golden-eval/golden-eval-overrides.yaml"
BACKEND = ("Deployment", "chepb-backend", "backend")
GOLDEN_EVAL = ("CronJob", "chepb-run-golden-eval", "run-golden-eval")
OUTPUT_VOLUME = "eval-output"
HELDOUT_KEY_ENV = "GOLDEN_EVAL_HELDOUT_AGE_IDENTITY"


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


def _find(docs: list[dict[str, Any]], kind: str, name: str) -> dict[str, Any] | None:
    return next(
        (d for d in docs if d.get("kind") == kind and (d.get("metadata") or {}).get("name") == name),
        None,
    )


def _template(doc: dict[str, Any]) -> dict[str, Any]:
    spec = doc.get("spec") or {}
    if doc.get("kind") == "CronJob":
        spec = ((spec.get("jobTemplate") or {}).get("spec")) or {}
    return spec.get("template") or {}


def _container(template: dict[str, Any], name: str) -> dict[str, Any]:
    for c in (template.get("spec") or {}).get("containers") or []:
        if c.get("name") == name:
            return c
    return {}


def _set_env(env: list[dict[str, Any]], name: str, value: str) -> None:
    """replacements 的語意：同名項目就地改值，沒有就附加到最後（options.create）。"""
    for e in env:
        if e.get("name") == name:
            e.pop("valueFrom", None)
            e["value"] = value
            return
    env.append({"name": name, "value": value})


def _set_secret_env(env: list[dict[str, Any]], name: str, *, secret: str, key: str, optional: bool) -> None:
    """同 `_set_env`，但值來自 Secret：就地改（含清掉原本的 value），沒有就附加。"""
    ref = {"valueFrom": {"secretKeyRef": {"name": secret, "key": key, "optional": optional}}}
    for e in env:
        if e.get("name") == name:
            e.pop("value", None)
            e.update(ref)
            return
    env.append({"name": name, **ref})


def expected_from_backend(backend: dict[str, Any], overrides: dict[str, str]) -> dict[str, Any]:
    """chepb-backend 的值套上 golden-eval-overrides——即 overlay replacements 應產出的結果。"""
    tmpl = _template(backend)
    c = _container(tmpl, BACKEND[2])
    labels = dict((tmpl.get("metadata") or {}).get("labels") or {})
    labels["app"] = overrides["app"]
    env = copy.deepcopy(c.get("env") or [])
    _set_env(env, "OTEL_SERVICE_NAME", overrides["app"])
    _set_env(env, "LANGFUSE_TRACING_ENVIRONMENT", overrides["LANGFUSE_TRACING_ENVIRONMENT"])
    _set_env(env, "OTEL_EXPORTER_OTLP_ENDPOINT", overrides["OTEL_EXPORTER_OTLP_ENDPOINT"])
    # held-out 封存題庫的私鑰：Job 專屬，後端不需要它（也不該有）。
    _set_secret_env(
        env,
        HELDOUT_KEY_ENV,
        secret=overrides["heldout-key-secret-name"],
        key=overrides["heldout-key-secret-key"],
        optional=overrides["heldout-key-optional"] == "true",
    )
    mounts = copy.deepcopy(c.get("volumeMounts") or [])
    mounted = {m.get("name") for m in mounts}
    volumes = [copy.deepcopy(v) for v in (tmpl.get("spec") or {}).get("volumes") or [] if v.get("name") in mounted]
    mounts.append({"name": OUTPUT_VOLUME, "mountPath": overrides["eval-output-mount-path"]})
    volumes.append({"name": OUTPUT_VOLUME, "emptyDir": {"sizeLimit": overrides["eval-output-size-limit"]}})
    return {
        "labels": labels,
        "env": env,
        "envFrom": copy.deepcopy(c.get("envFrom") or []),
        "volumeMounts": mounts,
        "volumes": _by_name(volumes),
    }


def _by_name(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # volumes 的順序沒有語意（replacements 依列名順序建立），比對時不計順序。
    return sorted(items, key=lambda x: str(x.get("name")))


def actual_from_golden_eval(cronjob: dict[str, Any]) -> dict[str, Any]:
    tmpl = _template(cronjob)
    c = _container(tmpl, GOLDEN_EVAL[2])
    return {
        "labels": (tmpl.get("metadata") or {}).get("labels") or {},
        "env": c.get("env") or [],
        "envFrom": c.get("envFrom") or [],
        "volumeMounts": c.get("volumeMounts") or [],
        "volumes": _by_name((tmpl.get("spec") or {}).get("volumes") or []),
    }


def compare(backend: dict[str, Any], cronjob: dict[str, Any], overrides: dict[str, str]) -> list[str]:
    want = expected_from_backend(backend, overrides)
    got = actual_from_golden_eval(cronjob)
    return [
        f"{field}: CronJob 與「chepb-backend 套上 golden-eval-overrides」不一致\n"
        f"    want={want[field]}\n    got ={got[field]}"
        for field in want
        if want[field] != got[field]
    ]


def load_overrides() -> dict[str, str]:
    return yaml.safe_load(OVERRIDES.read_text())["data"]


def check_overlay(overlay: str, overrides: dict[str, str]) -> int:
    docs = kustomize_build(str(REPO_ROOT / overlay), allow_standalone_kustomize=True)
    backend = _find(docs, *BACKEND[:2])
    cronjob = _find(docs, *GOLDEN_EVAL[:2])
    if backend is None or cronjob is None:
        error(f"{overlay}: 找不到 {'/'.join(BACKEND[:2]) if backend is None else '/'.join(GOLDEN_EVAL[:2])}")
        return 1
    problems = compare(backend, cronjob, overrides)
    for p in problems:
        error(f"{overlay}: {p}")
    if problems:
        error(f"{overlay}: 檢查 overlay 的 golden eval replacements 區塊是否完整（見 components/golden-eval）")
        return 1
    info(f"OK: {overlay} golden eval Job 與 chepb-backend 同源")
    return 0


def selftest() -> int:
    overrides = {
        "app": "chepb-run-golden-eval",
        "LANGFUSE_TRACING_ENVIRONMENT": "golden-eval",
        "OTEL_EXPORTER_OTLP_ENDPOINT": "",
        "eval-output-mount-path": "/eval-output",
        "eval-output-size-limit": "64Mi",
        "heldout-key-secret-name": "chepb-golden-eval-heldout-key",
        "heldout-key-secret-key": "age-identity",
        "heldout-key-optional": "true",
    }
    backend = {
        "kind": "Deployment",
        "metadata": {"name": "chepb-backend"},
        "spec": {
            "template": {
                "metadata": {"labels": {"app": "chepb-backend", "valkey-cache-access": "true"}},
                "spec": {
                    "containers": [
                        {
                            "name": "backend",
                            "env": [
                                {"name": "A", "value": "1"},
                                {"name": "OTEL_SERVICE_NAME", "value": "chepb-backend"},
                            ],
                            "envFrom": [{"configMapRef": {"name": "cfg-abc"}}],
                            "volumeMounts": [{"name": "cfg", "mountPath": "/app/config/x.yaml"}],
                        }
                    ],
                    # seed 只給 init container 用，不該被搬到 golden eval。
                    "volumes": [
                        {"name": "cfg", "configMap": {"name": "cfg-abc"}},
                        {"name": "seed", "configMap": {"name": "seed-abc"}},
                    ],
                },
            }
        },
    }
    want = expected_from_backend(backend, overrides)
    good = {
        "kind": "CronJob",
        "metadata": {"name": "chepb-run-golden-eval"},
        "spec": {
            "jobTemplate": {
                "spec": {
                    "template": {
                        "metadata": {"labels": want["labels"]},
                        "spec": {
                            "containers": [
                                {
                                    "name": "run-golden-eval",
                                    "env": want["env"],
                                    "envFrom": want["envFrom"],
                                    "volumeMounts": want["volumeMounts"],
                                }
                            ],
                            "volumes": want["volumes"],
                        },
                    }
                }
            }
        },
    }
    if compare(backend, good, overrides):
        error("selftest: 與推導結果相同的 CronJob 不該報錯")
        return 1
    if [e["value"] for e in want["env"] if e["name"] == "OTEL_SERVICE_NAME"] != ["chepb-run-golden-eval"]:
        error("selftest: OTEL_SERVICE_NAME 應就地改成 overrides.app，不重複附加")
        return 1

    # 2026-09-11 prod 複本的形狀：標籤停在改名前、env 帶舊值。
    stale = copy.deepcopy(good)
    tmpl = stale["spec"]["jobTemplate"]["spec"]["template"]
    tmpl["metadata"]["labels"] = {"app": "chepb-run-golden-eval", "valkey-access": "true"}
    tmpl["spec"]["containers"][0]["env"].append({"name": "KEYCLOAK_ADMIN_CLIENT_ID", "value": "chepb-staging-admin"})
    fields = {p.split(":", 1)[0] for p in compare(backend, stale, overrides)}
    if fields != {"labels", "env"}:
        error(f"selftest: 過期的標籤與 env 都要被抓到（得到 {fields}）")
        return 1

    if [v["name"] for v in want["volumes"]] != ["cfg", OUTPUT_VOLUME]:
        error(f"selftest: 只搬主容器有掛的 volume（得到 {[v['name'] for v in want['volumes']]}）")
        return 1

    # 後端主容器新增掛載、overlay 沒跟著列 volume：只剩輸出用的 emptyDir。
    missing = copy.deepcopy(good)
    missing["spec"]["jobTemplate"]["spec"]["template"]["spec"]["volumes"] = [
        v for v in want["volumes"] if v["name"] == OUTPUT_VOLUME
    ]
    if not compare(backend, missing, overrides):
        error("selftest: 少了從 chepb-backend 複製的 volumes 要被抓到")
        return 1

    # 封存題庫私鑰的 env 缺席（replacements 少列一條）：評測會靜默變成 heldout not_run。
    no_key = copy.deepcopy(good)
    no_key_env = no_key["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"]
    no_key_env[:] = [e for e in no_key_env if e["name"] != HELDOUT_KEY_ENV]
    if {p.split(":", 1)[0] for p in compare(backend, no_key, overrides)} != {"env"}:
        error("selftest: 少了封存題庫私鑰的 env 要被抓到")
        return 1
    key_env = next(e for e in want["env"] if e["name"] == HELDOUT_KEY_ENV)
    if key_env["valueFrom"]["secretKeyRef"] != {
        "name": "chepb-golden-eval-heldout-key",
        "key": "age-identity",
        "optional": True,
    }:
        error(f"selftest: 封存題庫私鑰的 secretKeyRef 不對（得到 {key_env}）")
        return 1

    info("selftest OK")
    return 0


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    overrides = load_overrides()
    return max(check_overlay(o, overrides) for o in APP_OVERLAYS)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
