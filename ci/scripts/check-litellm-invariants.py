#!/usr/bin/env python3
"""
check-litellm-invariants.py

LiteLLM 清單有兩組不變式，少了任何一個都不會有錯誤，只是行為默默退化：

1. **強制 IPv4**：叢集 pod 沒有全域 IPv6，上游 DNS 含 AAAA 時 openai SDK 丟 Connection error，
   LiteLLM 映成 HTTP 500、沒有 fallback，使用者看到「這次無法完成查詢」（2026-09-19）。
   根治是讓 LiteLLM 行程的 getaddrinfo 只走 AF_INET：`sitecustomize.py` 強制 family=AF_INET，
   經 ConfigMap（kustomization 的 configMapGenerator 產生）掛進 Deployment，PYTHONPATH 指到掛載目錄。
   鏈上任何一環斷掉（PYTHONPATH 被蓋掉、volume 名稱對不上、ConfigMap 沒產生、腳本被改空）都不報錯。
   不是把 readiness 指去 /health?model=default——全域 primary 掛掉時會把 backup 一起摘掉。
2. **主備援自動轉移**：全靠 LiteLLM 原生設定——`background_health_checks`＋`enable_health_check_routing`
   讓不健康的 deployment 被路由排除。任一開關被拿掉都沒有錯誤，只是主動排除默默失效、primary 掛掉時
   要等請求失敗才轉（2026-08-20 曾整組移除自動轉移，2026-10-02 以原生機制重做）。

驗的是**渲染結果**（staging、prod 兩個 app overlay）：overlay 的 patch 蓋掉 base 也抓得到，
configMapGenerator 的雜湊後綴與 volume 引用由 kustomize 回寫，比對檔案文字會漏。
backend 的 ROLE_MODEL_GROUPS（structured／batch 群組存在）屬應用原始碼，不在這裡驗。

Usage:
  python3 ci/scripts/check-litellm-invariants.py
  python3 ci/scripts/check-litellm-invariants.py --selftest
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from _np_manifest_lib import kustomize_build

SCRIPT_NAME = "check-litellm-invariants"
OVERLAYS = ("apps/overlays/staging", "apps/overlays/prod")
DEPLOYMENT = "litellm-proxy"
CONFIG_PREFIX = "litellm-config"
IPV4_PREFIX = "litellm-ipv4"
IPV4_DIR = "/etc/litellm-ipv4"
IPV4_FILE = "sitecustomize.py"
#: 自動轉移賴以運作的原生開關，都在 general_settings 底下。
REQUIRED_FAILOVER = ("background_health_checks", "enable_health_check_routing")


def _by_name(docs: list[dict[str, Any]], kind: str, prefix: str) -> list[dict[str, Any]]:
    """名稱等於 prefix，或是 prefix＋kustomize 雜湊後綴（-<10 碼>）。"""
    out = []
    for d in docs:
        name = (d.get("metadata") or {}).get("name", "")
        if d.get("kind") == kind and (name == prefix or (name.startswith(prefix + "-") and "-" not in name[len(prefix) + 1 :])):
            out.append(d)
    return out


def violations(docs: list[dict[str, Any]]) -> list[str]:
    errs: list[str] = []
    deployment = next((d for d in docs if d.get("kind") == "Deployment" and d["metadata"]["name"] == DEPLOYMENT), None)
    if deployment is None:
        return [f"渲染結果沒有 Deployment {DEPLOYMENT}"]
    spec = deployment["spec"]["template"]["spec"]
    containers = spec.get("containers") or []
    main = next((c for c in containers if c.get("name") == DEPLOYMENT), None)
    if main is None:
        return [f"Deployment {DEPLOYMENT} 沒有名為 {DEPLOYMENT} 的主容器"]

    # ── 強制 IPv4 ────────────────────────────────────────────────────────────
    env = {e["name"]: e for e in main.get("env") or []}
    pythonpath = (env.get("PYTHONPATH") or {}).get("value", "")
    if IPV4_DIR not in pythonpath.split(":"):
        errs.append(f"{DEPLOYMENT} 的 PYTHONPATH={pythonpath!r} 不含 {IPV4_DIR}（sitecustomize.py 不會被 Python 載入）")
    mounts = [m for m in main.get("volumeMounts") or [] if m.get("mountPath") == IPV4_DIR]
    if not mounts:
        errs.append(f"{DEPLOYMENT} 沒有把任何 volume 掛在 {IPV4_DIR}")
    volumes = {v["name"]: v for v in spec.get("volumes") or []}
    for m in mounts:
        cm_name = ((volumes.get(m["name"]) or {}).get("configMap") or {}).get("name", "")
        cms = [c for c in _by_name(docs, "ConfigMap", IPV4_PREFIX) if c["metadata"]["name"] == cm_name]
        if not cms:
            errs.append(f"掛在 {IPV4_DIR} 的 volume {m['name']!r} 沒有對應到渲染出的 ConfigMap（引用 {cm_name!r}）")
            continue
        source = (cms[0].get("data") or {}).get(IPV4_FILE, "")
        if not source:
            errs.append(f"ConfigMap {cm_name} 沒有 {IPV4_FILE}（configMapGenerator 沒有從 sitecustomize.py 產生）")
        elif "socket.AF_INET" not in source or "getaddrinfo" not in source:
            errs.append(f"ConfigMap {cm_name} 的 {IPV4_FILE} 沒有以 socket.AF_INET 包住 getaddrinfo")

    # ── 主備援自動轉移 ────────────────────────────────────────────────────────
    configs = _by_name(docs, "ConfigMap", CONFIG_PREFIX)
    if not configs:
        errs.append(f"渲染結果沒有 ConfigMap {CONFIG_PREFIX}")
    for cm in configs:
        try:
            cfg = yaml.safe_load((cm.get("data") or {}).get("config.yaml", "")) or {}
        except yaml.YAMLError as exc:
            errs.append(f"ConfigMap {cm['metadata']['name']} 的 config.yaml 不是合法 YAML：{exc}")
            continue
        general = cfg.get("general_settings") or {}
        for key in REQUIRED_FAILOVER:
            if general.get(key) is not True:
                errs.append(
                    f"{cm['metadata']['name']} 的 general_settings.{key} 必須是 true，實際 {general.get(key)!r}"
                    "（主備援自動轉移的健康訊號）"
                )
    return errs


def main() -> int:
    failed = False
    for overlay in OVERLAYS:
        errs = violations(kustomize_build(overlay))
        for e in errs:
            print(f"[{SCRIPT_NAME}] ERROR: {overlay}: {e}", file=sys.stderr)
        failed |= bool(errs)
        if not errs:
            print(f"[{SCRIPT_NAME}] ✓ {overlay}")
    return 1 if failed else 0


def _selftest() -> int:
    good_py = "import socket\n_o = socket.getaddrinfo\nsocket.getaddrinfo = lambda *a: _o(a[0], a[1], socket.AF_INET)\n"
    good_cfg = "general_settings:\n  background_health_checks: true\n  enable_health_check_routing: true\n"
    good = [
        {
            "kind": "Deployment",
            "metadata": {"name": DEPLOYMENT},
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {
                                "name": DEPLOYMENT,
                                "env": [{"name": "PYTHONPATH", "value": IPV4_DIR}],
                                "volumeMounts": [{"name": "litellm-ipv4", "mountPath": IPV4_DIR}],
                            }
                        ],
                        "volumes": [{"name": "litellm-ipv4", "configMap": {"name": "litellm-ipv4-abc1234567"}}],
                    }
                }
            },
        },
        {"kind": "ConfigMap", "metadata": {"name": "litellm-ipv4-abc1234567"}, "data": {IPV4_FILE: good_py}},
        {"kind": "ConfigMap", "metadata": {"name": "litellm-config-xyz1234567"}, "data": {"config.yaml": good_cfg}},
    ]
    assert violations(good) == [], violations(good)

    def mutate(fn) -> list[str]:
        docs = copy.deepcopy(good)
        fn(docs)
        return violations(docs)

    container = lambda d: d[0]["spec"]["template"]["spec"]["containers"][0]  # noqa: E731
    cases = {
        "PYTHONPATH 被蓋掉": lambda d: container(d).update(env=[{"name": "PYTHONPATH", "value": "/other"}]),
        "沒有 PYTHONPATH": lambda d: container(d).update(env=[]),
        "volumeMount 拿掉": lambda d: container(d).update(volumeMounts=[]),
        "volume 指到不存在的 ConfigMap": lambda d: d[0]["spec"]["template"]["spec"]["volumes"][0]["configMap"].update(name="litellm-ipv4-gone000000"),
        "sitecustomize 沒產生": lambda d: d[1]["data"].clear(),
        "sitecustomize 不再強制 AF_INET": lambda d: d[1]["data"].update({IPV4_FILE: "import socket\n"}),
        "background_health_checks 拿掉": lambda d: d[2]["data"].update({"config.yaml": "general_settings:\n  enable_health_check_routing: true\n"}),
        "enable_health_check_routing 被關": lambda d: d[2]["data"].update({"config.yaml": good_cfg.replace("enable_health_check_routing: true", "enable_health_check_routing: false")}),
        "開關寫成字串": lambda d: d[2]["data"].update({"config.yaml": good_cfg.replace("background_health_checks: true", 'background_health_checks: "true"')}),
        "開關搬到別的區塊": lambda d: d[2]["data"].update({"config.yaml": "router_settings:\n  background_health_checks: true\n  enable_health_check_routing: true\n"}),
        "litellm-config 沒渲染出來": lambda d: d.pop(2),
    }
    for name, fn in cases.items():
        assert mutate(fn), f"selftest 失敗：「{name}」應該被擋下"
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
