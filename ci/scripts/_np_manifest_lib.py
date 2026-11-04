#!/usr/bin/env python3
"""
_np_manifest_lib.py

Shared manifest-loading / kustomize-rendering / pod-template helpers for the
NetworkPolicy CI gating scripts: check-workload-egress-np.py,
check-httproute-np-ingress.py, check-np-capability-labels.py,
check-workload-connection-labels.py.

Import-only module -- no CLI entrypoint besides --selftest.

Scope discipline: only functions verified byte-identical (or made
behavior-preserving via explicit per-caller parameters) across the 4 scripts
live here. Each caller's own business-rule tables (capability maps,
exemption lists, connection signatures), its own raw-manifest-tree-walk vs
kustomize-rendered input choice, and its own app-label-selector extraction
(httproute.py checks "app" OR "app.kubernetes.io/name") stay in the caller.
Those were considered for extraction and deliberately left alone -- the shapes
are similar but not identical, and forcing them into one parameterized helper
risked silently narrowing or widening NetworkPolicy selector-match coverage for
little duplication removed.

The exception is labels_match_selector(): a full matchLabels + matchExpressions
evaluation has one correct meaning, and check-workload-egress-np.py needed the
same one check-np-capability-labels.py already had. It was moved here verbatim
rather than copied, so a fix to selector semantics cannot land in one script and
silently miss the other.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# Which overlays the NP guards check -- the single source of truth.
#
# Each guard used to hard-code its own identical copy of this list, and every
# call site (lefthook pre-push, ci/scripts/run-deploy-gates.sh) pasted
# a third and fourth. The copies were already out of sync before this was
# centralised: pre-push ran check-np-capability-labels.py over four overlays
# while CI ran it over two, so the last line of defence covered less than the
# hook a developer can bypass with --no-verify. Adding an environment meant
# editing several places, and missing one silently narrowed a gate rather than
# breaking anything -- the same failure shape these guards exist to catch.
# check-np-transition-safety.py needs APP_OVERLAYS too and now shares this copy
# instead of carrying a fifth.
#
# Call sites now pass no overlay arguments at all; each guard declares which of
# these lists its invariant applies to.
# ---------------------------------------------------------------------------

APP_OVERLAYS: list[str] = [
    "apps/overlays/prod",
    "apps/overlays/staging",
]

INFRA_OVERLAYS: list[str] = [
    "infrastructure/overlays/prod",
    "infrastructure/overlays/staging",
]


def load_all_docs(k8s_dir: str, subdirs: tuple[Path, ...] = (Path("."),)) -> list[dict[str, Any]]:
    """Walk k8s_dir/<subdir> for *.yaml, parse every YAML document, skip unparsable files.

    Pass subdirs=_paths.MANIFEST_DIRS with the repo root: the root also holds
    non-manifest YAML (ci/, tests/, CI's rendered/).

    Verbatim shared by check-workload-egress-np.py and
    check-httproute-np-ingress.py (raw-manifest-tree-walk input path -- these
    two scripts never see kustomize-rendered output, by design).
    """
    docs: list[dict[str, Any]] = []
    paths = [p for d in subdirs for p in sorted((Path(k8s_dir) / d).rglob("*.yaml"))]
    for path in paths:
        try:
            with open(path) as fh:
                for doc in yaml.safe_load_all(fh):
                    if isinstance(doc, dict):
                        docs.append(doc)
        except Exception:
            pass
    return docs


def kustomize_build(
    overlay_path: str,
    *,
    allow_standalone_kustomize: bool = False,
    error_prefix: str = "ERROR: kustomize failed for",
) -> list[dict[str, Any]]:
    """Render an overlay via kustomize, parse the multi-doc YAML output.

    check-np-capability-labels.py calls this with defaults kept as-is: only
    tries `kubectl kustomize`; if the binary itself is missing, the
    FileNotFoundError propagates uncaught, exactly matching that script's
    original (no try/except around subprocess.run at all).

    check-workload-connection-labels.py calls this with
    allow_standalone_kustomize=True to keep its existing fallback to a
    standalone `kustomize build` binary when `kubectl` is unavailable, and
    passes its own error_prefix wording.

    Both callers exit(2) on a total build failure, matching original
    behavior exactly.
    """
    argvs = [["kubectl", "kustomize", overlay_path]]
    if allow_standalone_kustomize:
        argvs.append(["kustomize", "build", overlay_path])

    for argv in argvs:
        try:
            result = subprocess.run(argv, capture_output=True, text=True)
        except FileNotFoundError:
            if len(argvs) == 1:
                raise
            continue
        if result.returncode == 0:
            return [d for d in yaml.safe_load_all(result.stdout) if isinstance(d, dict)]
        print(f"{error_prefix} {overlay_path}:\n{result.stderr}", file=sys.stderr)
        sys.exit(2)

    print("ERROR: neither 'kubectl kustomize' nor 'kustomize build' available", file=sys.stderr)
    sys.exit(2)


def pod_template(doc: dict[str, Any]) -> dict[str, Any] | None:
    """Return the pod template dict for Deployment/StatefulSet/DaemonSet/Job/CronJob, else None.

    Verbatim from check-workload-connection-labels.py. Used directly by
    check-workload-connection-labels.py, and as the base for
    pod_template_labels() below (used by check-np-capability-labels.py).
    """
    kind = doc.get("kind", "")
    spec = doc.get("spec") or {}
    try:
        if kind in ("Deployment", "StatefulSet", "DaemonSet", "Job"):
            return spec["template"]
        if kind == "CronJob":
            return spec["jobTemplate"]["spec"]["template"]
    except (KeyError, TypeError):
        return None
    return None


def pod_template_labels(doc: dict[str, Any]) -> dict[str, str] | None:
    """Return just the pod template's labels, or None.

    Composed from pod_template(), but replicates
    check-np-capability-labels.py's original exception boundary exactly: a
    template that exists but has a missing/malformed `metadata` key also
    yields None (not {}) here, matching the original single try/except that
    spanned the deeper `["metadata"]` access in that script.
    """
    tmpl = pod_template(doc)
    if tmpl is None:
        return None
    try:
        return (tmpl["metadata"] or {}).get("labels", {})
    except (KeyError, TypeError):
        return None


def labels_match_selector(pod_labels: dict[str, Any], selector: dict[str, Any]) -> bool:
    """Return True if pod_labels satisfy a podSelector (matchLabels + matchExpressions).

    Verbatim from check-np-capability-labels.py, now also used by
    check-workload-egress-np.py. An empty selector imposes no constraint and so
    matches every pod -- k8s semantics, and what both callers want: each decides
    separately what a blanket policy is allowed to imply (egress-np.py, unlike
    capability-labels.py, additionally requires the policy to open a non-DNS port).

    Applies unchanged to a CiliumNetworkPolicy `endpointSelector`, which has the
    same matchLabels/matchExpressions shape as a `podSelector`.
    """
    for k, v in (selector.get("matchLabels") or {}).items():
        if pod_labels.get(k) != v:
            return False
    for expr in (selector.get("matchExpressions") or []):
        key = expr["key"]
        op = expr.get("operator", "")
        values = expr.get("values", [])
        val = pod_labels.get(key)
        if op == "In" and val not in values:
            return False
        if op == "NotIn" and val in values:
            return False
        if op == "Exists" and key not in pod_labels:
            return False
        if op == "DoesNotExist" and key in pod_labels:
            return False
    return True


def all_containers(tmpl: dict[str, Any]) -> list[dict[str, Any]]:
    """Return initContainers + containers from a pod template, in that order.

    Used by check-workload-connection-labels.py to scan every container,
    initContainers included, for its evidence signatures.
    """
    podspec = tmpl.get("spec") or {}
    return (podspec.get("initContainers") or []) + (podspec.get("containers") or [])


def literal_text(container: dict[str, Any]) -> str:
    """Concatenate manifest-visible literal text: command, args, literal env values.

    Excludes env sourced from
    secrets/configmaps (valueFrom) and envFrom — those are not literal
    evidence of a dialed connection (each caller applies its own, separate
    logic for anything it needs from valueFrom).
    """
    parts: list[str] = []
    parts += container.get("command") or []
    parts += container.get("args") or []
    for env in container.get("env") or []:
        val = env.get("value")
        if isinstance(val, str):
            parts.append(val)
    return "\n".join(str(p) for p in parts)


def _selftest() -> int:
    import tempfile

    # load_all_docs: unreadable/malformed file is skipped, not fatal; valid docs kept.
    with tempfile.TemporaryDirectory() as d:
        bad = Path(d) / "bad.yaml"
        bad.write_text(": not: valid: yaml: [")
        good = Path(d) / "good.yaml"
        good.write_text("kind: Pod\nmetadata:\n  name: x\n")
        docs = load_all_docs(d)
        assert docs == [{"kind": "Pod", "metadata": {"name": "x"}}], (
            "load_all_docs should skip bad.yaml and keep good.yaml"
        )

    # pod_template: Deployment/StatefulSet/Job return spec.template;
    # CronJob nests one level deeper via jobTemplate.spec.template.
    assert pod_template({"kind": "Deployment", "spec": {"template": {"x": 1}}}) == {"x": 1}
    assert pod_template({"kind": "StatefulSet", "spec": {"template": {"x": 1}}}) == {"x": 1}
    assert pod_template({"kind": "DaemonSet", "spec": {"template": {"x": 1}}}) == {"x": 1}
    assert pod_template({"kind": "Job", "spec": {"template": {"x": 1}}}) == {"x": 1}
    assert pod_template(
        {"kind": "CronJob", "spec": {"jobTemplate": {"spec": {"template": {"y": 2}}}}}
    ) == {"y": 2}
    assert pod_template({"kind": "Service", "spec": {}}) is None, "unmatched kind must return None"
    assert pod_template({"kind": "Deployment", "spec": {}}) is None, (
        "missing template key must return None, not raise"
    )

    # pod_template_labels: composed correctly, including the metadata-missing edge case.
    assert pod_template_labels(
        {"kind": "Deployment", "spec": {"template": {"metadata": {"labels": {"app": "x"}}}}}
    ) == {"app": "x"}
    assert pod_template_labels({"kind": "Deployment", "spec": {"template": {}}}) is None, (
        "template with no metadata key must return None (matches original KeyError boundary)"
    )
    assert pod_template_labels(
        {"kind": "Deployment", "spec": {"template": {"metadata": None}}}
    ) == {}, "metadata: null must yield {} like the original `or {}` guard"
    assert pod_template_labels({"kind": "Service", "spec": {}}) is None

    # labels_match_selector: matchLabels, every matchExpressions operator, and the
    # empty-selector case (no constraint -> matches everything).
    assert labels_match_selector({"app": "x"}, {}), "empty selector matches every pod"
    assert labels_match_selector({"app": "x", "postgres-access": "true"},
                                 {"matchLabels": {"postgres-access": "true"}})
    assert not labels_match_selector({"app": "x"}, {"matchLabels": {"postgres-access": "true"}})
    _in = {"matchExpressions": [{"key": "app", "operator": "In", "values": ["a", "b"]}]}
    assert labels_match_selector({"app": "a"}, _in)
    assert not labels_match_selector({"app": "c"}, _in)
    _notin = {"matchExpressions": [{"key": "app", "operator": "NotIn", "values": ["a"]}]}
    assert not labels_match_selector({"app": "a"}, _notin)
    assert labels_match_selector({"app": "c"}, _notin)
    _exists = {"matchExpressions": [{"key": "example-access", "operator": "Exists"}]}
    assert labels_match_selector({"example-access": "true"}, _exists)
    assert not labels_match_selector({"app": "x"}, _exists)
    _absent = {"matchExpressions": [{"key": "example-access", "operator": "DoesNotExist"}]}
    assert labels_match_selector({"app": "x"}, _absent)
    assert not labels_match_selector({"example-access": "true"}, _absent)

    # all_containers: initContainers before containers, missing keys default to [].
    assert all_containers({"spec": {"initContainers": [{"name": "i"}], "containers": [{"name": "c"}]}}) == [
        {"name": "i"},
        {"name": "c"},
    ]
    assert all_containers({"spec": {}}) == []

    # literal_text: command + args + literal env values joined; valueFrom env ignored.
    assert literal_text({"command": ["sh"], "args": ["-c", "echo hi"]}) == "sh\n-c\necho hi"
    assert literal_text({"env": [{"name": "X", "value": "v"}, {"name": "Y", "valueFrom": {"secretKeyRef": {}}}]}) == "v"
    assert literal_text({}) == ""

    print("_np_manifest_lib selftest OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    print("This module has no standalone check; run with --selftest.", file=sys.stderr)
    sys.exit(2)
