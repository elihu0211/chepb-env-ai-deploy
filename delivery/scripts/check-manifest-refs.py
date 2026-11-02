#!/usr/bin/env python3
"""
check-manifest-refs.py
======================
對每個 kustomize overlay 執行 build，然後驗證：

1. **ConfigMap ref check**：每個 volume.configMap.name 引用在同一 overlay
   output 裡必須有對應的 ConfigMap 資源（kind: ConfigMap）。
   捕捉「volume 引用不存在的 ConfigMap 導致 pod ContainerCreating 卡住」。

2. **Orphan volumeMount check**：每個 container volumeMount 必須有對應的 volume。

3. **Orphan volume check**：每個非 emptyDir/secret volume 必須被至少一個
   container mount（未使用 volume 代表 manifest 有 stale 設定）。

注意：Secret 不做存在性檢查——Secret 來自 ExternalSecret / SealedSecret /
CNPG / 手動建立，kustomize output 不一定包含 Secret 本體。

執行：
    python3 infra/delivery/scripts/check-manifest-refs.py <root>
    python3 infra/delivery/scripts/check-manifest-refs.py .

依賴：PyYAML（py3-yaml on Alpine, pyyaml on pip）、kubectl（PATH 上）
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

import yaml
from _np_manifest_lib import pod_template


def load_manifests(text: str) -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all(text) if d]


def pod_specs(docs: list[dict[str, Any]]):
    """Yield (kind, name, pod_spec) for every workload in docs."""
    for d in docs:
        kind = d.get("kind", "")
        name = d.get("metadata", {}).get("name", "?")
        tmpl = pod_template(d)
        spec = (tmpl or {}).get("spec") if tmpl else None
        if spec:
            yield kind, name, spec


def check_overlay(overlay_path: str) -> list[str]:
    """Build overlay and return list of error strings (empty = OK)."""
    result = subprocess.run(
        ["kubectl", "kustomize", overlay_path],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        # Build failure is handled by validate-kustomize.sh; skip here.
        return []

    docs = load_manifests(result.stdout)
    errors: list[str] = []

    # Collect every ConfigMap name produced by this overlay
    known_cms: set[str] = {
        d["metadata"]["name"]
        for d in docs
        if d.get("kind") == "ConfigMap" and d.get("metadata", {}).get("name")
    }

    for kind, name, spec in pod_specs(docs):
        volumes: dict[str, dict] = {
            v["name"]: v for v in spec.get("volumes", [])
        }
        # StatefulSets define PVCs via volumeClaimTemplates at spec level,
        # not inside spec.template.spec.volumes — add them as valid names.
        if kind == "StatefulSet":
            for vct in (
                next(
                    (
                        d.get("spec", {}).get("volumeClaimTemplates", [])
                        for d in docs
                        if d.get("kind") == "StatefulSet"
                        and d.get("metadata", {}).get("name") == name
                    ),
                    [],
                )
            ):
                vct_name = vct.get("metadata", {}).get("name")
                if vct_name:
                    volumes.setdefault(vct_name, {"_vct": True})
        all_containers = spec.get("initContainers", []) + spec.get("containers", [])
        mounted_names: set[str] = set()

        for container in all_containers:
            cname = container.get("name", "?")
            for vm in container.get("volumeMounts", []):
                vname = vm.get("name", "")
                mounted_names.add(vname)
                if vname not in volumes:
                    errors.append(
                        f"{kind}/{name}: container '{cname}' mounts volume "
                        f"'{vname}' but no such volume is defined"
                    )

        for vname, vol in volumes.items():
            # Check ConfigMap existence
            cm_ref = vol.get("configMap", {}).get("name")
            if cm_ref and cm_ref not in known_cms:
                errors.append(
                    f"{kind}/{name}: volume '{vname}' references ConfigMap "
                    f"'{cm_ref}' which does not exist in this overlay output"
                )

            # Orphan volume (skip emptyDir and secrets — secrets come from
            # ExternalSecret/CNPG and won't appear in kustomize output)
            is_empty_dir = "emptyDir" in vol
            is_secret = "secret" in vol
            if not is_empty_dir and not is_secret and vname not in mounted_names:
                errors.append(
                    f"{kind}/{name}: volume '{vname}' is defined but never "
                    f"mounted by any container"
                )

    return errors


def main(root: str) -> int:
    # Discover every overlay directory (depth-3 under infra/k8s/**/overlays/*)
    k8s_root = os.path.join(root, "infra", "k8s")
    overlays: list[str] = []
    for dirpath, dirnames, filenames in os.walk(k8s_root):
        dirnames.sort()
        # Only descend into overlay env dirs (e.g. overlays/prod), not deeper
        rel = os.path.relpath(dirpath, k8s_root)
        parts = rel.split(os.sep)
        if len(parts) == 3 and parts[1] == "overlays":
            # parts = [group, "overlays", env]
            kpath = os.path.join(dirpath, "kustomization.yaml")
            kpath_yml = os.path.join(dirpath, "kustomization.yml")
            if os.path.exists(kpath) or os.path.exists(kpath_yml):
                overlays.append(dirpath)
            # Don't recurse deeper
            dirnames.clear()

    if not overlays:
        print("❌ No overlays found under infra/k8s/**/overlays/*")
        return 1

    all_errors: list[tuple[str, str]] = []
    for overlay in sorted(overlays):
        label = os.path.relpath(overlay, root)
        errs = check_overlay(overlay)
        for e in errs:
            all_errors.append((label, e))

    if all_errors:
        print(f"❌ Found {len(all_errors)} manifest reference error(s):\n")
        for label, e in all_errors:
            print(f"  [{label}] {e}")
        return 1

    print(f"✓ All manifest ConfigMap references valid ({len(overlays)} overlays checked)")
    return 0


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    sys.exit(main(root))
