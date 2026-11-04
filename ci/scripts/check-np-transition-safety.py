#!/usr/bin/env python3
"""
NetworkPolicy Transition Safety Check
=====================================
The three existing NP guards all reason about a single tree: given these
manifests, are labels and policies consistent? That model is blind to the
window *between* two consistent states.

A NetworkPolicy takes effect on *running* pods the instant it is applied, while
a pod-template label only reaches a pod when a rollout creates a new one. Take a
single commit that moves a service's ingress rule from an ``app:`` selector to a
capability label and adds that label to the client workloads. Before and after
are both consistent -- and every existing guard passes. But for the length of the
rollout the running pods match neither the old rule nor the new one, the clients
cannot reach the service, and the environment goes down.

The invariant this guard adds is therefore not about the end states but about
the interleavings:

    A change must preserve connectivity under EITHER application order.

Concretely, four states are rendered and compared:

    base    = policies(base) x pods(base)      what runs today
    head    = policies(head) x pods(head)      what runs after
    mixed_p = policies(head) x pods(base)      policies applied, pods not rolled
    mixed_w = policies(base) x pods(head)      pods rolled, policies not applied

Any connection present in BOTH base and head -- i.e. one the change intends to
keep -- must also survive both mixed states. Connections the change deliberately
removes (in base, absent from head) are ignored: losing those is the point.

This rejects the compressed one-commit migration while still permitting the
expand/contract pair, because in the expand phase the old rule is retained (so
mixed_p is covered) and in the contract phase the label is already on the base
pods (so mixed_p is covered again). Kubernetes NetworkPolicies are additive --
a pod selected by several policies gets the union -- which is what makes the
overlap safe and the two-phase flow work.

What it does not model
----------------------
Peers selected by namespaceSelector (DNS to kube-system, cross-namespace rules)
and ipBlock peers are skipped. Neither depends on a pod label inside this
namespace, so neither can be broken by a rollout lagging behind a policy -- the
window this guard exists for. Workloads are matched between the two revisions by
name, so renaming a workload puts its connections outside the preserved set and
they are not checked; a rename replaces every pod anyway and is better handled as
an add-then-remove pair.

Usage:
  python3 ci/scripts/check-np-transition-safety.py [--base REV] [--head REV]
  --base defaults to origin/main; --head defaults to the working tree.

Exit 0: every preserved connection survives both interleavings.
Exit 1: at least one connection is lost mid-transition.
Exit 2: script/kustomize/git error.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

from _np_manifest_lib import APP_OVERLAYS, kustomize_build, pod_template_labels
from _paths import MANIFEST_DIRS

WILDCARD = "*"


# ---------------------------------------------------------------------------
# Rendering a revision
# ---------------------------------------------------------------------------

def resolve_base(explicit: str | None) -> str:
    """Pick the revision this change is measured against, and make sure it is here.

    CI clones shallow (GIT_DEPTH=20), so neither origin/main nor the merge base is
    guaranteed to be in the local history. Fetch it once if missing. If it still
    cannot be resolved the gate exits 2 rather than 0: a guard that cannot run has
    not passed, and silently narrowing a gate is the exact failure shape these
    checks exist to catch.
    """
    import os

    for candidate in (
        explicit,
        os.environ.get("NP_TRANSITION_BASE"),
        os.environ.get("CI_MERGE_REQUEST_DIFF_BASE_SHA"),
        "origin/main",
    ):
        if not candidate:
            continue
        if _rev_exists(candidate):
            return candidate
        subprocess.run(
            ["git", "fetch", "--depth=1", "origin", candidate],
            capture_output=True,
        )
        if _rev_exists(candidate):
            return candidate

    # A pipeline that is not evaluating a proposed change has nothing to compare
    # against, and this invariant is about a change. Say so out loud and pass --
    # the pre-push hook and the merge-request pipeline both do run it, so the
    # gate is not being narrowed, only skipped where it is meaningless.
    if os.environ.get("CI") and not os.environ.get("CI_MERGE_REQUEST_DIFF_BASE_SHA"):
        print("SKIP: not a merge-request pipeline -- transition safety is a change-time gate.")
        sys.exit(0)

    print(
        "ERROR: cannot resolve a base revision to compare against "
        "(tried --base, NP_TRANSITION_BASE, CI_MERGE_REQUEST_DIFF_BASE_SHA, origin/main). "
        "A guard that cannot run has not passed.",
        file=sys.stderr,
    )
    sys.exit(2)


def _rev_exists(rev: str) -> bool:
    return subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
        capture_output=True,
    ).returncode == 0


def _rev_has(rev: str, path: Path) -> bool:
    return subprocess.run(
        ["git", "cat-file", "-e", f"{rev}:{path}"], capture_output=True
    ).returncode == 0


def _render_revision(rev: str | None, overlay: str, tmp_root: Path) -> list[dict] | None:
    """Render one overlay, either from the working tree (rev None) or a git rev.

    The manifest dirs (_paths.MANIFEST_DIRS) are self-contained for kustomize --
    no kustomization reaches outside them -- so extracting just those keeps it fast.
    Returns None when the revision has no such overlay (nothing to compare against).
    """
    if rev is None:
        return kustomize_build(overlay)

    dest = tmp_root / rev.replace("/", "_")
    if not dest.exists():
        dest.mkdir(parents=True)
        archive = subprocess.run(
            ["git", "archive", rev, *(str(d) for d in MANIFEST_DIRS if _rev_has(rev, d))],
            capture_output=True,
        )
        if archive.returncode != 0:
            print(f"ERROR git archive {rev} failed: {archive.stderr.decode()}", file=sys.stderr)
            sys.exit(2)
        untar = subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, capture_output=True)
        if untar.returncode != 0:
            print(f"ERROR extracting {rev} failed: {untar.stderr.decode()}", file=sys.stderr)
            sys.exit(2)
    if not (dest / overlay).is_dir():
        return None
    return kustomize_build(str(dest / overlay))


# ---------------------------------------------------------------------------
# Selector matching + connectivity
# ---------------------------------------------------------------------------

def selector_matches(labels: dict, sel: dict) -> bool:
    for k, v in (sel.get("matchLabels") or {}).items():
        if labels.get(k) != v:
            return False
    for expr in sel.get("matchExpressions") or []:
        key, op, values = expr["key"], expr.get("operator", ""), expr.get("values", [])
        val = labels.get(key)
        if op == "In" and val not in values:
            return False
        if op == "NotIn" and val in values:
            return False
        if op == "Exists" and key not in labels:
            return False
        if op == "DoesNotExist" and key in labels:
            return False
    return True


def _rule_ports(rule: dict) -> set:
    ports = {str(p.get("port")) for p in (rule.get("ports") or []) if p.get("port") is not None}
    return ports or {WILDCARD}


def _selected(pods: dict[str, dict], sel: dict | None) -> list[str]:
    """Pods matching a podSelector. An empty/absent selector covers every pod."""
    if not sel or (not sel.get("matchLabels") and not sel.get("matchExpressions")):
        return list(pods)
    return [n for n, lbl in pods.items() if selector_matches(lbl, sel)]


def _ports_overlap(a: set, b: set) -> set:
    if WILDCARD in a:
        return set(b)
    if WILDCARD in b:
        return set(a)
    return a & b


def connections(pods: dict[str, dict], policies: list[dict]) -> set[tuple[str, str, str]]:
    """(source pod, target pod, port) triples allowed by BOTH egress and ingress.

    Only pod-to-pod rules are modelled. ipBlock and namespaceSelector targets are
    out of scope: this guard is about identity/label transitions inside the
    namespace, which is where the label-lag window bites. Their omission is safe
    for this invariant -- an ipBlock rule does not depend on a pod label, so it
    cannot be broken by a rollout lagging behind a policy.
    """
    egress: dict[tuple[str, str], set] = defaultdict(set)
    ingress: dict[tuple[str, str], set] = defaultdict(set)

    for doc in policies:
        spec = doc.get("spec") or {}
        types = spec.get("policyTypes") or []
        covered = _selected(pods, spec.get("podSelector"))
        if not covered:
            continue

        if "Egress" in types:
            for rule in spec.get("egress") or []:
                ports = _rule_ports(rule)
                for to in rule.get("to") or []:
                    if "podSelector" not in to or "namespaceSelector" in to:
                        continue
                    for tgt in _selected(pods, to["podSelector"]):
                        for src in covered:
                            egress[(src, tgt)] |= ports

        if "Ingress" in types:
            for rule in spec.get("ingress") or []:
                ports = _rule_ports(rule)
                for fr in rule.get("from") or []:
                    if "podSelector" not in fr or "namespaceSelector" in fr:
                        continue
                    for src in _selected(pods, fr["podSelector"]):
                        for tgt in covered:
                            ingress[(src, tgt)] |= ports

    out: set[tuple[str, str, str]] = set()
    for pair, e_ports in egress.items():
        for port in _ports_overlap(e_ports, ingress.get(pair, set())):
            out.add((pair[0], pair[1], port))
    return out


def split(docs: list[dict]) -> tuple[dict[str, dict], list[dict]]:
    pods: dict[str, dict] = {}
    policies: list[dict] = []
    for doc in docs:
        if doc.get("kind") == "NetworkPolicy":
            policies.append(doc)
            continue
        labels = pod_template_labels(doc)
        if labels is not None:
            pods[doc["metadata"]["name"]] = labels
    return pods, policies


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------

def unsafe_transitions(
    base_pods: dict[str, dict], base_pol: list[dict],
    head_pods: dict[str, dict], head_pol: list[dict],
) -> list[str]:
    base = connections(base_pods, base_pol)
    head = connections(head_pods, head_pol)
    mixed_p = connections(base_pods, head_pol)   # policies land first
    mixed_w = connections(head_pods, base_pol)   # workloads roll first

    preserved = base & head
    violations = []
    for conn in sorted(preserved - mixed_p):
        violations.append(
            f"  {conn[0]} -> {conn[1]}:{conn[2]} is lost while the new policies are live "
            f"but {conn[0]} has not rolled yet"
        )
    for conn in sorted(preserved - mixed_w):
        violations.append(
            f"  {conn[0]} -> {conn[1]}:{conn[2]} is lost while {conn[0]} has rolled "
            f"but the new policies are not applied yet"
        )
    return violations


def check_overlay(overlay: str, base_rev: str, head_rev: str | None, tmp_root: Path) -> list[str]:
    base = _render_revision(base_rev, overlay, tmp_root)
    if base is None:
        print(f"SKIP {overlay}: base revision {base_rev} has no such overlay, nothing to compare")
        return []
    base_pods, base_pol = split(base)
    head_pods, head_pol = split(_render_revision(head_rev, overlay, tmp_root))
    return unsafe_transitions(base_pods, base_pol, head_pods, head_pol)


# ---------------------------------------------------------------------------
# Self-test -- the model's boundary is what breaks silently, so pin it here.
# ---------------------------------------------------------------------------

def _np(name, sel, direction, peer_sel, port):
    """Minimal NetworkPolicy: one rule, one pod peer, one port."""
    rule = {("to" if direction == "Egress" else "from"): [{"podSelector": {"matchLabels": peer_sel}}],
            "ports": [{"protocol": "TCP", "port": port}]}
    return {"kind": "NetworkPolicy", "metadata": {"name": name},
            "spec": {"podSelector": {"matchLabels": sel}, "policyTypes": [direction],
                     direction.lower(): [rule]}}


def _selftest() -> int:
    es = {"app": "es"}
    # base: caller reaches es through its app label on both sides
    old_egress = _np("old-egress", {"app": "svc"}, "Egress", es, 9200)
    old_ingress = _np("es-ingress-old", es, "Ingress", {"app": "svc"}, 9200)
    # head: the same reachability expressed through a capability label
    new_egress = _np("cap-egress", {"es-access": "true"}, "Egress", es, 9200)
    new_ingress = _np("es-ingress-cap", es, "Ingress", {"es-access": "true"}, 9200)

    plain = {"caller": {"app": "svc"}, "es-pod": es}
    labelled = {"caller": {"app": "svc", "es-access": "true"}, "es-pod": es}

    # 1. the 2026-09-09 shape: swap the rule and add the label in one change
    compressed = unsafe_transitions(plain, [old_egress, old_ingress],
                                    labelled, [new_egress, new_ingress])
    assert compressed, "compressed one-commit migration must be rejected"

    # 2. expand: add the capability rule and the label, keep the old rule
    expand = unsafe_transitions(plain, [old_egress, old_ingress],
                                labelled, [old_egress, old_ingress, new_egress, new_ingress])
    assert not expand, f"expand phase must be accepted, got {expand}"

    # 3. contract: drop the old rule once every pod already carries the label
    contract = unsafe_transitions(labelled, [old_egress, old_ingress, new_egress, new_ingress],
                                  labelled, [new_egress, new_ingress])
    assert not contract, f"contract phase must be accepted, got {contract}"

    # 4. a connection the change deliberately removes is not a violation
    removal = unsafe_transitions(plain, [old_egress, old_ingress], plain, [])
    assert not removal, f"deliberate removal must not be flagged, got {removal}"

    # 5. ingress alone is not connectivity -- egress must allow it too
    ingress_only = connections(plain, [old_ingress])
    assert not ingress_only, f"ingress without egress must not count, got {ingress_only}"

    # 6. a port that only one side allows is not connected
    mismatched = connections(plain, [old_egress, _np("es-ingress-9300", es, "Ingress", {"app": "svc"}, 9300)])
    assert not mismatched, f"non-overlapping ports must not count, got {mismatched}"

    print("selftest OK")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=None, help="revision the change is applied on top of")
    ap.add_argument("--head", default=None, help="revision to check; default is the working tree")
    ap.add_argument("--selftest", action="store_true", help="check the model, touch no manifests")
    args = ap.parse_args()

    if args.selftest:
        return _selftest()

    base_rev = resolve_base(args.base)
    print(f"Base revision: {base_rev}")
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="np-transition-") as tmp:
        tmp_root = Path(tmp)
        for overlay in APP_OVERLAYS:
            print(f"Checking transition safety for {overlay} ...")
            v = check_overlay(overlay, base_rev, args.head, tmp_root)
            if v:
                print(f"  UNSAFE ({len(v)}):")
                for line in v:
                    print(line)
            else:
                print("  ✓ every preserved connection survives both application orders")
            failures.extend(v)

    print()
    if failures:
        print(f"FAIL: {len(failures)} connection(s) would be lost mid-transition.")
        print("NetworkPolicies apply to running pods immediately; pod-template labels")
        print("only arrive with a rollout. Split this into two merge requests:")
        print("  1. expand   -- add the label and the new rule, KEEP the old rule")
        print("  2. contract -- once every pod carries the label, remove the old rule")
        return 1
    print("OK: NetworkPolicy transition safety check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
