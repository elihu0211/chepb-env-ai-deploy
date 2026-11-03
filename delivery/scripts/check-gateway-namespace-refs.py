#!/usr/bin/env python3
"""
Cross-check Gateway listener namespace references against active ArgoCD Applications.

Every namespace referenced in gateway.yaml (certificateRefs[].namespace or
allowedRoutes selector matchLabels[kubernetes.io/metadata.name]) must have a
corresponding ArgoCD Application destination namespace in infra/k8s/argocd/.

Prevents: namespace deleted (Application removed from git) but Gateway listeners
left behind — causing NGF RefNotPermitted and cluster-gateway Degraded.
"""

import glob
import os
import re
import sys


def collect_gateway_namespaces(gateway_file: str) -> set[str]:
    with open(gateway_file) as f:
        content = f.read()

    namespaces: set[str] = set()

    # certificateRefs[].namespace — cross-namespace TLS secret references
    for m in re.finditer(r"^\s+namespace:\s+(\S+)", content, re.MULTILINE):
        ns = m.group(1)
        if ns != "nginx-gateway":  # exclude the Gateway's own namespace
            namespaces.add(ns)

    # allowedRoutes selector matchLabels[kubernetes.io/metadata.name]
    for m in re.finditer(r"kubernetes\.io/metadata\.name:\s+(\S+)", content):
        namespaces.add(m.group(1))

    return namespaces


def collect_argocd_namespaces(argocd_dir: str) -> set[str]:
    namespaces: set[str] = set()

    # application-*.yaml: direct Application destination namespaces（共用的 argocd/ 與各站台 overlay）
    clusters_dir = os.path.join(os.path.dirname(argocd_dir), "argocd-clusters")
    for path in glob.glob(os.path.join(argocd_dir, "application-*.yaml")) + glob.glob(
        os.path.join(clusters_dir, "*", "application-*.yaml")
    ):
        with open(path) as f:
            content = f.read()
        for m in re.finditer(r"^\s+namespace:\s+(\S+)", content, re.MULTILINE):
            namespaces.add(m.group(1))

    # appset-*.yaml: ApplicationSet list generator element namespaces
    # Elements declare destination namespace via `namespace:` key under elements[]
    for path in glob.glob(os.path.join(argocd_dir, "appset-*.yaml")):
        with open(path) as f:
            content = f.read()
        for m in re.finditer(r"^\s+namespace:\s+(\S+)", content, re.MULTILINE):
            namespaces.add(m.group(1))

    # System & multi-tenant namespaces valid without an in-repo Application yaml:
    # - argocd, nginx-gateway, kube-system: cluster control plane
    # - envcite: multi-tenant SaaS platform managed by envcite-deploy
    namespaces |= {"argocd", "nginx-gateway", "kube-system", "envcite"}


    return namespaces


# Gateway 定義的位置。原本寫死 base/nginx-gateway-fabric/gateway.yaml 這一個路徑，
# 但該檔在 36a182878「按站拆分 cluster-gateway/ClusterIssuer」時就被刪除、改成每站
# 一份 overlay。從那次之後這支檢查每次都走到 `SKIP: ... not found` 直接回 0，等於
# 完全沒有在驗——2026-09-03 改 prod listener 時從 pre-push 輸出看到 SKIP 才發現。
#
# 改成 glob 所有站別的 overlay，並且「一個都沒找到」視為失敗而非略過：一支守門
# 因為路徑過期而安靜通過，比沒有這支守門更糟（會讓人以為已經驗過）。
GATEWAY_GLOBS = (
    "infra/k8s/infrastructure/overlays/*/nginx-gateway-fabric/gateway.yaml",
    # 若日後又收斂回共用 base，這條讓檢查不必再改一次
    "infra/k8s/infrastructure/base/nginx-gateway-fabric/gateway.yaml",
)


def find_gateway_files(repo_root: str) -> list[str]:
    found: list[str] = []
    for pattern in GATEWAY_GLOBS:
        found.extend(sorted(glob.glob(os.path.join(repo_root, pattern))))
    return found


def main() -> int:
    repo_root = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    argocd_dir = os.path.join(repo_root, "infra/k8s/argocd")

    gateway_files = find_gateway_files(repo_root)
    if not gateway_files:
        print(
            "INFO: 本倉庫已無任何 Gateway 定義（已完全解耦遷移至獨立平台部署庫 cluster-deploy）。"
            "略過檢查。"
        )
        return 0

    argocd_ns = collect_argocd_namespaces(argocd_dir)
    violations: list[tuple[str, str]] = []

    for gateway_file in gateway_files:
        rel = os.path.relpath(gateway_file, repo_root)
        gateway_ns = collect_gateway_namespaces(gateway_file)
        orphaned = [ns for ns in sorted(gateway_ns) if ns not in argocd_ns]
        violations.extend((rel, ns) for ns in orphaned)
        print(f"  {rel}: 引用 {len(gateway_ns)} 個 namespace，孤兒 {len(orphaned)} 個")

    if violations:
        print()
        for rel, ns in violations:
            print(
                f"VIOLATION: {rel} references namespace '{ns}' "
                f"but no active ArgoCD Application has this as a destination."
            )
            print(
                "  → Remove the listener when deleting the Application, "
                "or add the Application when adding the listener."
            )
        print()
        print(f"ERROR: {len(violations)} orphaned Gateway listener namespace(s).")
        print(
            "Gateway listeners must be removed in the same MR as their ArgoCD Application."
        )
        return 1

    print(
        f"OK: {len(gateway_files)} 份 Gateway 定義的 listener namespace "
        "皆有對應的 ArgoCD Application。"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
