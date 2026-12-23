#!/usr/bin/env python3
"""
NetworkPolicy Capability Label Consistency Check
=================================================
Validates bidirectional consistency between pod capability labels and NetworkPolicy
access control in rendered overlay manifests.

Two invariants checked per overlay:

  FORWARD: Every pod that has an egress path to a capability-protected service
           MUST carry the corresponding capability label.
           (Detects: pod reaches service at runtime but NP blocks ingress.)

  REVERSE: Every pod that carries a capability label MUST have at least one
           egress path to the corresponding service.
           (Detects: stale/orphaned capability label with no matching egress.)

Usage:
  python3 check-np-capability-labels.py [overlay-path ...]
  Defaults to both apps overlays (prod + staging) if no args given.

Exit 0: all consistent.  Exit 1: forward violations.  Exit 2: script error.

Dependencies: python3 (>=3.10), pyyaml, kubectl kustomize (or standalone kustomize).
"""
from __future__ import annotations

import re
import sys
from collections import defaultdict
from typing import Any

from _np_manifest_lib import APP_OVERLAYS, INFRA_OVERLAYS, labels_match_selector, pod_template_labels
from _np_manifest_lib import kustomize_build as _kustomize_build

# ---------------------------------------------------------------------------
# Service → capability label mapping
# Derived from our NP design: each service has one ingress capability label.
# ---------------------------------------------------------------------------
# Each entry: (predicate on target podSelector labels) → capability_label
_RAW_MAP: list[tuple[Any, str]] = [
    # PostgreSQL CNPG (any cluster)
    (lambda lbl: any(k.startswith("cnpg.io/cluster") for k in lbl), "postgres-access"),
    # Application services
    (lambda lbl: lbl.get("app") == "chepb-embedding",             "embedding-access"),
    # -cache 變體要排在前面：fullmatch 本身不會誤配（"chepb-valkey-cache" 不 fullmatch
    # r"(chepb|staging)-valkey"），但兩條規則各自獨立成立時，_RAW_MAP 的走訪順序決定
    # 哪一條先命中——cache 是這個 app 值唯一該對到的能力，順序寫在這裡只是讓意圖明確。
    (lambda lbl: re.fullmatch(r"(chepb|staging)-valkey-cache",
                              lbl.get("app", "")),                 "valkey-cache-access"),
    (lambda lbl: re.fullmatch(r"(chepb|staging)-valkey",
                              lbl.get("app", "")),                 "valkey-access"),
    (lambda lbl: re.fullmatch(r"(chepb|staging)-seaweedfs",
                              lbl.get("app", "")),                 "seaweedfs-access"),
    (lambda lbl: lbl.get("app") == "litellm-proxy",               "litellm-access"),
    (lambda lbl: lbl.get("app") == "chepb-gotenberg",             "gotenberg-access"),
    (lambda lbl: lbl.get("app") == "chepb-ocr-vpn",               "ocr-gateway-access"),
]

# Reverse: capability label → service display name (for error messages only)
CAPABILITY_SERVICE: dict[str, str] = {
    "postgres-access":  "postgres (cnpg.io/cluster)",
    "embedding-access": "chepb-embedding:8000",
    "valkey-access":    "valkey:6379",
    "valkey-cache-access": "valkey-cache:6379",
    "seaweedfs-access": "seaweedfs:8333",
    "litellm-access":   "litellm-proxy:4000",
    "gotenberg-access": "chepb-gotenberg:3000",
    "ocr-gateway-access": "chepb-ocr-vpn:4000",
}

ALL_CAPABILITY_LABELS = set(CAPABILITY_SERVICE)


def capability_for_target(target_labels: dict[str, str]) -> str | None:
    for pred, cap in _RAW_MAP:
        if pred(target_labels):
            return cap
    return None


# ---------------------------------------------------------------------------
# Manifest parsing helpers
# ---------------------------------------------------------------------------

def kustomize_build(overlay_path: str) -> list[dict]:
    return _kustomize_build(overlay_path, error_prefix="ERROR kustomize build failed for")


# ---------------------------------------------------------------------------
# Core check
# ---------------------------------------------------------------------------

def check_overlay(overlay_path: str) -> tuple[list[str], list[str]]:
    """
    Returns (forward_violations, reverse_warnings) for the overlay.

    forward_violations: pods that have egress to a capability service but lack the label.
    reverse_warnings:   pods that have a capability label but no egress to the service.
    """
    docs = kustomize_build(overlay_path)

    # 1. Collect pod name → template labels
    pods: dict[str, dict[str, str]] = {}
    for doc in docs:
        name = doc["metadata"]["name"]
        labels = pod_template_labels(doc)
        if labels is not None:
            pods[name] = labels

    # 2. Build egress map: pod_name → set of capability labels for services it reaches
    #    by iterating all egress NPs in the overlay.
    pod_reachable_caps: dict[str, set[str]] = defaultdict(set)

    for doc in docs:
        if doc.get("kind") != "NetworkPolicy":
            continue
        spec = doc.get("spec", {}) or {}
        if "Egress" not in (spec.get("policyTypes") or []):
            continue
        np_selector = spec.get("podSelector") or {}

        # Pods covered by this egress NP
        covered: list[tuple[str, dict]] = []
        if not np_selector or (
            not np_selector.get("matchLabels") and
            not np_selector.get("matchExpressions")
        ):
            # Empty podSelector → covers all pods
            covered = list(pods.items())
        else:
            covered = [
                (n, lbl) for n, lbl in pods.items()
                if labels_match_selector(lbl, np_selector)
            ]

        if not covered:
            continue

        # Capabilities reachable via this NP's egress rules
        for rule in (spec.get("egress") or []):
            for to in (rule.get("to") or []):
                target_sel = (to.get("podSelector") or {}).get("matchLabels", {})
                if not target_sel:
                    continue
                cap = capability_for_target(target_sel)
                if not cap:
                    continue
                for pod_name, _ in covered:
                    pod_reachable_caps[pod_name].add(cap)

    # 3. FORWARD check: pod has egress route → must have capability label
    forward_violations: list[str] = []
    for pod_name, reachable_caps in pod_reachable_caps.items():
        pod_labels = pods.get(pod_name, {})
        for cap in sorted(reachable_caps):
            if pod_labels.get(cap) != "true":
                svc = CAPABILITY_SERVICE.get(cap, cap)
                forward_violations.append(
                    f"  pod/{pod_name}: has egress to {svc} "
                    f"but missing label '{cap}: \"true\"'"
                )

    # 4. REVERSE check: pod has capability label → must have egress route
    reverse_warnings: list[str] = []
    for pod_name, pod_labels in pods.items():
        for cap in ALL_CAPABILITY_LABELS:
            if pod_labels.get(cap) == "true":
                if cap not in pod_reachable_caps.get(pod_name, set()):
                    svc = CAPABILITY_SERVICE.get(cap, cap)
                    reverse_warnings.append(
                        f"  pod/{pod_name}: has label '{cap}' "
                        f"but no egress path to {svc}"
                    )

    return forward_violations, reverse_warnings


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

# Capability labels are a cluster-wide convention, so this check spans the
# infrastructure overlays too. They carry no capability label today, which is
# exactly why CI running only the apps overlays went unnoticed: the missing
# coverage cost nothing until the first infrastructure pod grows one.
DEFAULT_OVERLAYS = [*APP_OVERLAYS, *INFRA_OVERLAYS]


def main() -> int:
    overlays = sys.argv[1:] or DEFAULT_OVERLAYS
    all_forward: list[str] = []
    all_reverse: list[str] = []

    for overlay in overlays:
        print(f"Checking {overlay} ...")
        fwd, rev = check_overlay(overlay)
        if fwd:
            print(f"  FORWARD violations ({len(fwd)}):")
            for v in fwd:
                print(v)
        if rev:
            print(f"  REVERSE warnings ({len(rev)}):")
            for v in rev:
                print(v)
        if not fwd and not rev:
            print("  ✓ all capability labels consistent")
        all_forward.extend(fwd)
        all_reverse.extend(rev)

    print()
    if all_forward:
        print(f"FAIL: {len(all_forward)} forward violation(s) — "
              "pods missing capability labels for services they can reach.")
        print("These pods will fail at runtime: the service ingress NP will block them.")
        return 1
    if all_reverse:
        # Reverse-only: warn but don't fail (stale labels are less critical than missing ones)
        print(f"WARN: {len(all_reverse)} reverse warning(s) — "
              "pods have capability labels with no matching egress path.")
        print("Consider removing the stale labels (least-privilege).")
    if not all_forward:
        print("OK: capability label consistency check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
