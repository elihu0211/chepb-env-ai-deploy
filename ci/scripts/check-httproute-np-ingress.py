#!/usr/bin/env python3
"""
check-httproute-np-ingress.py

Invariant: every Service referenced by an HTTPRoute backendRef must have
a NetworkPolicy ingress rule allowing traffic from the Gateway namespace
(nginx-gateway) or any namespace (broad selector).

Usage (from repo root):
  python3 ci/scripts/check-httproute-np-ingress.py [<k8s-dir>]
  k8s-dir defaults to the repo root (walks _paths.MANIFEST_DIRS)

Exit 0: all HTTPRoute backends are covered
Exit 1: at least one backend lacks a NetworkPolicy ingress allowance

Dependencies: python3 + pyyaml
"""
from __future__ import annotations

import sys

from _exemptions import Exemptions
from _np_manifest_lib import load_all_docs
from _paths import MANIFEST_DIRS

GATEWAY_NS: frozenset[str] = frozenset({"nginx-gateway", "kube-system"})

SCRIPT_NAME = "check-httproute-np-ingress"

# 這個檢查靜態走 YAML 樹，無法把某些 backendRef Service 關聯到它的 NetworkPolicy。
# 豁免走 _exemptions.Exemptions：每條都要理由，而且**未被用到的條目會讓這支檢查失敗**
# （Ruff RUF100 / ESLint reportUnusedDisableDirectives 的判準，見該模組 docstring）。
#
# 2026-09-09 導入時清掉兩條已經腐爛的：vault-infra 與 dgx-vllm 移除後這支的輸出逐字
# 不變，代表當下沒有任何 HTTPRoute 指向它們。需要時再加回來並附上當時的理由——現在
# 少了豁免會明確報錯，不是靜默放行。
#
# 2026-10-01 清掉第三條 argocd-server：它的理由（跨 namespace backendRef、NetworkPolicy 不在這棵樹）
# 兩項都不成立——HTTPRoute 與 Service 同在 argocd namespace，infrastructure/base/networkpolicy/
# argocd.yaml 也有對應政策，移除後這支檢查照樣通過。它能留這麼久，是因為迴圈先問豁免再判覆蓋，
# 已被涵蓋的 Service 也會讓豁免看起來有用，未使用偵測永遠不觸發；現在改成先判覆蓋、確定會違規才問。
EXEMPT = Exemptions(SCRIPT_NAME, {})

ROLLOUT_SUFFIXES: tuple[str, ...] = ("-active", "-preview", "-stable", "-canary")



def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def warn(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] WARN: {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


def collect_backend_services(docs: list[dict]) -> set[str]:
    names: set[str] = set()
    for doc in docs:
        if doc.get("kind") != "HTTPRoute":
            continue
        for rule in (doc.get("spec") or {}).get("rules") or []:
            for ref in rule.get("backendRefs") or []:
                name = ref.get("name", "")
                if name:
                    names.add(name)
    return names


def collect_service_selectors(docs: list[dict]) -> dict[str, str]:
    result: dict[str, str] = {}
    for doc in docs:
        if doc.get("kind") != "Service":
            continue
        name = (doc.get("metadata") or {}).get("name", "")
        selector = (doc.get("spec") or {}).get("selector") or {}
        app = selector.get("app") or selector.get("app.kubernetes.io/name", "")
        if name and app:
            result[name] = app
    return result


def _np_pod_selector_apps(doc: dict) -> list[str]:
    sel = (doc.get("spec") or {}).get("podSelector") or {}
    apps: list[str] = []
    labels = sel.get("matchLabels") or {}
    app = labels.get("app") or labels.get("app.kubernetes.io/name", "")
    if app:
        apps.append(app)
    for expr in sel.get("matchExpressions") or []:
        if expr.get("key") in ("app", "app.kubernetes.io/name"):
            apps.extend(expr.get("values") or [])
    return apps


def collect_np_covered_apps(docs: list[dict]) -> set[str]:
    covered: set[str] = set()
    for doc in docs:
        if doc.get("kind") != "NetworkPolicy":
            continue
        for ingress_rule in (doc.get("spec") or {}).get("ingress") or []:
            for from_entry in ingress_rule.get("from") or []:
                ns_sel = from_entry.get("namespaceSelector")
                # Empty dict (or missing) = broad selector (allows all namespaces)
                if ns_sel is None or ns_sel == {}:
                    covered.update(_np_pod_selector_apps(doc))
                    break
                labels = (ns_sel or {}).get("matchLabels") or {}
                if labels.get("kubernetes.io/metadata.name", "") in GATEWAY_NS:
                    covered.update(_np_pod_selector_apps(doc))
                    break
    return covered


def lookup_app_label(svc: str, selectors: dict[str, str]) -> str:
    if svc in selectors:
        return selectors[svc]
    # Rollout-managed services have no spec.selector in git; strip known suffixes
    # to derive the app label from the base service name.
    name = svc
    for suffix in ROLLOUT_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def main() -> int:
    k8s_dir = sys.argv[1] if len(sys.argv) > 1 else "."

    info(f"Scanning HTTPRoute backends in {k8s_dir} ...")
    docs = load_all_docs(k8s_dir, MANIFEST_DIRS)

    backends = collect_backend_services(docs)
    if not backends:
        info("No HTTPRoute backendRefs found -- nothing to check.")
        return 0

    info(f"Building Service -> pod selector map from {k8s_dir} ...")
    selectors = collect_service_selectors(docs)

    info(f"Scanning NetworkPolicy gateway ingress coverage in {k8s_dir} ...")
    covered = collect_np_covered_apps(docs)

    failed = False
    for svc in sorted(backends):
        app = lookup_app_label(svc, selectors)
        if covered and app in covered:
            info(f"  ✓ {svc} (app={app}) -- NetworkPolicy ingress from gateway found")
            continue
        # 先判覆蓋、確定會違規之後才問豁免：先問豁免的話，一個其實已被涵蓋的 Service 也會讓它的
        # 豁免看起來有用，未使用偵測就永遠不會觸發（argocd-server 就這樣留了一條過時的豁免）。
        if EXEMPT.allows(svc):
            warn(f"  ~ {svc} -- exempt: {EXEMPT.reason(svc)}")
            continue
        if not covered:
            error(f"  ✗ {svc} (app={app}) -- no NetworkPolicy with gateway ingress found at all")
        else:
            error(
                f"  ✗ {svc} (app={app}) -- no NetworkPolicy ingress from gateway namespace"
                f" covers this app"
            )
        failed = True

    if not failed:
        info("All HTTPRoute backends are covered by NetworkPolicy. ✓")
        return EXEMPT.report()

    error("Some HTTPRoute backends lack a NetworkPolicy ingress from the gateway. See above.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
