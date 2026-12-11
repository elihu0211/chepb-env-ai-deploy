#!/usr/bin/env python3
"""
check-workload-egress-np.py

Invariant: every Job and CronJob pod template in an app overlay must be
selected by at least one NetworkPolicy that actually grants egress.

``default-deny-all`` (podSelector ``{}``, policyTypes ``[Ingress, Egress]``,
no egress rules) blocks all egress in the chepb / chepb-staging namespaces.
A Job that dials postgres/valkey/an HTTP service fails **silently** at
runtime when nothing grants it a matching egress route -- the connection
hangs to the pod's deadline instead of erroring. This check catches that gap
at CI time.

What "grants egress" means here
-------------------------------
A policy counts only when it opens something beyond DNS. Two policies in
every app overlay select every pod and must never be read as coverage:

  * ``default-deny-all`` -- policyTypes lists Egress but there are no egress
    rules at all. It is the policy that *creates* the requirement.
  * ``allow-dns`` -- podSelector ``{}``, port 53 only. Name resolution is not
    the egress the workload came for.

The repo states that reading itself: ``allow-gotenberg-egress`` is DNS-only
on purpose ("LibreOffice converts locally, no external network calls
needed"), i.e. a DNS-only policy is documented as granting nothing.

Until 2026-09-09 this script added an ``__all__`` sentinel for any
empty-podSelector egress policy and short-circuited every workload to
"covered". Both policies above hit that branch, so the check could never
fail -- it reported a green tick for every workload without ever consulting a
policy. Copying the manifest tree to a scratch dir, deleting every file containing
``podSelector: {}`` and re-running turned all 37 of those ticks into failures
(chepb-kg-audit, chepb-classify-concept-facets,
chepb-backfill-concept-embeddings, ...), which is
the measure of how much the sentinel was hiding: not 37 real production gaps,
but 37 workloads whose coverage had never actually been verified. Under the
check below all of them pass on their own merits.

Why kustomize-rendered overlays, not a raw tree walk
----------------------------------------------------
Dropping the sentinel alone does not fix it. A raw manifest-tree walk has no
namespace attribution, so the *argocd* namespace's
``allow-egress-intra-namespace`` and langfuse's
``langfuse-allow-intra-namespace`` -- empty-podSelector policies that *do*
grant real egress -- go on covering every chepb workload, and the check stays
vacuous in a new disguise. Rendering one overlay at a time keeps each policy
with the workloads it can actually reach. It also resolves the labels
kustomize patches in, which the raw tree does not show.

How a workload gets covered
---------------------------
The pod template's full label set is matched against each policy's selector,
so coverage may come from

  * an ``app`` label policy -- e.g. allow-keycloak-config-cli-egress;
  * a capability label policy -- allow-postgres-access-egress selecting
    ``postgres-access: "true"``, allow-jobs-egress selecting
    ``internet-egress: "true"``. This is the design the repo moved to in
    25e3f928a (identity allowlists -> capability labels) and is where most
    Job/CronJob pods get their egress; matching on ``app`` alone would flood
    this check with false positives;
  * a CiliumNetworkPolicy -- allow-stale-job-reaper-apiserver. stale-job-reaper
    carries no capability label and has no networking.k8s.io policy at all,
    only the Cilium one granting it the kube-apiserver entity;
  * annotation ``chepb.dev/no-pod-egress`` on the pod template, for a Job whose
    containers never dial. Image pulls are the node's kubelet, not pod egress;
    hanging ``internet-egress`` on that pod would open a route it does not use.
    The annotation only counts when the pod would otherwise fail this check, so
    leaving it on a pod that already has a real policy is an error.

Deliberately **not** conditional on a default-deny being present in the
overlay: "skip when nothing denies egress" would be a fresh short-circuit of
exactly the kind removed here. The overlays to check are named explicitly.

Scope is Job/CronJob, as before. Deployment/StatefulSet stay out: two of
them (chepb-embedding, chepb-gotenberg) have no egress
policy beyond DNS today, and gotenberg's is deliberate. Widening the scope is
a manifest decision, not a script fix.

Usage (from repo root):
  python3 ci/scripts/check-workload-egress-np.py [<overlay> ...]
  python3 ci/scripts/check-workload-egress-np.py --selftest
  Defaults to the apps prod + staging overlays.

Exit 0: every Job/CronJob pod is covered by an effective egress policy
Exit 1: at least one pod is not
Exit 2: script / kustomize error

Dependencies: python3 (>=3.10), pyyaml, kubectl kustomize (or kustomize).
"""
from __future__ import annotations

import sys
from typing import Any

from _exemptions import AnnotationExemptions
from _np_manifest_lib import APP_OVERLAYS, labels_match_selector, pod_template
from _np_manifest_lib import kustomize_build as _kustomize_build

SCRIPT_NAME = "check-workload-egress-np"

# 行程不連任何服務的 Job。映像拉取出節點的 kubelet 做，不走 Pod 網路。
# 值是理由代號；掛了卻已有真正的 egress policy 時，未使用偵測會失敗。
NO_POD_EGRESS = "chepb.dev/no-pod-egress"
OPT_OUT = AnnotationExemptions(SCRIPT_NAME, NO_POD_EGRESS)

DNS_PORT = "53"

# Apps overlays only, unlike check-np-capability-labels.py. This invariant is
# premised on a default-deny egress policy, which exists in chepb and
# chepb-staging but not in the namespaces the infrastructure overlays render to.
# Adding them turns ngf-dataplane-cert-reload into a false positive: the
# nginx-gateway namespace denies nothing, so that CronJob needs no egress policy.
DEFAULT_OVERLAYS = list(APP_OVERLAYS)


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


def kustomize_build(overlay: str) -> list[dict[str, Any]]:
    return _kustomize_build(overlay, allow_standalone_kustomize=True)


# ---------------------------------------------------------------------------
# "Does this policy grant egress the workload came for?"
# ---------------------------------------------------------------------------

def _rule_ports(rule: dict[str, Any]) -> list[Any]:
    """Flatten NetworkPolicy `ports:` and CiliumNetworkPolicy `toPorts[].ports:`."""
    ports: list[Any] = list(rule.get("ports") or [])
    for to_ports in rule.get("toPorts") or []:
        ports += list((to_ports or {}).get("ports") or [])
    return ports


def rule_opens_beyond_dns(rule: dict[str, Any]) -> bool:
    """True when the rule opens anything other than port 53.

    A rule with no port restriction opens every port, so it counts. A rule
    listing only port 53 (the `allow-dns` shape, UDP + TCP) does not.
    """
    ports = _rule_ports(rule)
    if not ports:
        return True
    for port in ports:
        if not isinstance(port, dict):
            return True
        if str(port.get("port")) != DNS_PORT:
            return True
        end_port = port.get("endPort")
        if end_port is not None and str(end_port) != DNS_PORT:
            # A 53..N range reaches past DNS.
            return True
    return False


def policy_grants_egress(rules: list[dict[str, Any]]) -> bool:
    """True when at least one rule opens something beyond DNS.

    False for `default-deny-all` (no rules) and for `allow-dns` (port 53
    only) -- the two policies whose blanket podSelector made this check
    vacuous.
    """
    return any(rule_opens_beyond_dns(r or {}) for r in rules)


def egress_policies(docs: list[dict[str, Any]]) -> list[tuple[str, str | None, dict, list]]:
    """Return (name, namespace, pod selector, egress rules) for every egress policy.

    Covers both networking.k8s.io NetworkPolicy (`podSelector`, gated on
    policyTypes) and cilium.io CiliumNetworkPolicy (`endpointSelector`, which
    has no policyTypes -- the presence of `spec.egress` is what makes it an
    egress policy).

    The namespace is carried because a policy only selects pods in its own
    namespace. One overlay renders to one namespace today, so this changes
    nothing here; it keeps the cross-namespace phantom coverage that made the
    raw tree walk vacuous from creeping back if an overlay ever renders two.
    """
    policies: list[tuple[str, str | None, dict, list]] = []
    for doc in docs:
        kind = doc.get("kind")
        spec = doc.get("spec") or {}
        if kind == "NetworkPolicy":
            if "Egress" not in (spec.get("policyTypes") or []):
                continue
            selector = spec.get("podSelector") or {}
        elif kind == "CiliumNetworkPolicy":
            if not spec.get("egress"):
                continue
            selector = spec.get("endpointSelector") or {}
        else:
            continue
        meta = doc.get("metadata") or {}
        policies.append((meta.get("name", "?"), meta.get("namespace"),
                         selector, spec.get("egress") or []))
    return policies


# ---------------------------------------------------------------------------
# Core check
# ---------------------------------------------------------------------------

def check_docs(docs: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """Return (covered_lines, failure_lines) for one rendered overlay."""
    policies = egress_policies(docs)
    covered: list[str] = []
    failures: list[str] = []

    for doc in docs:
        if doc.get("kind") not in ("Job", "CronJob"):
            continue
        tmpl = pod_template(doc) or {}
        labels = (tmpl.get("metadata") or {}).get("labels") or {}
        meta = doc.get("metadata") or {}
        name = meta.get("name", "?")
        namespace = meta.get("namespace")
        # Identify by app label when present (the historical output shape);
        # a pod template without one is still checked, never skipped.
        who = f"app={labels['app']}" if labels.get("app") else f"{doc['kind']}/{name}"

        granting: list[str] = []
        dns_only: list[str] = []
        for pol_name, pol_ns, selector, rules in policies:
            if pol_ns != namespace:
                continue
            if not labels_match_selector(labels, selector):
                continue
            (granting if policy_grants_egress(rules) else dns_only).append(pol_name)

        ann = (tmpl.get("metadata") or {}).get("annotations") or {}
        reason = str(ann.get(NO_POD_EGRESS) or "").strip()
        subject = f"{doc.get('kind')}/{name}"
        if reason:
            OPT_OUT.declared(subject, [reason])

        if granting:
            covered.append(f"  ✓ {who} -- egress via {', '.join(sorted(granting))}")
        elif reason and OPT_OUT.allows(subject, reason):
            # 先確定沒有任何 policy 算數，才接受宣告。先問豁免的話，已有通道的
            # Pod 也會讓 annotation 看起來有用，未使用偵測不會觸發。
            covered.append(f"  ✓ {who} -- no pod network ({NO_POD_EGRESS}={reason})")
        else:
            detail = (
                f" (selected only by {', '.join(sorted(dns_only))}, which grant no egress beyond DNS)"
                if dns_only else ""
            )
            failures.append(f"  ✗ {who} -- no NetworkPolicy grants this Job/CronJob egress{detail}")

    return covered, failures


def check_overlay(overlay: str) -> tuple[list[str], list[str]]:
    return check_docs(kustomize_build(overlay))


# ---------------------------------------------------------------------------
# Self-test -- guards the false-negative boundary that regressed silently
# ---------------------------------------------------------------------------

def _selftest() -> int:
    def job(app: str, **extra: str) -> dict:
        labels = {"app": app}
        labels.update(extra)
        return {
            "kind": "Job",
            "metadata": {"name": app},
            "spec": {"template": {"metadata": {"labels": labels}}},
        }

    def np(name: str, selector: dict, egress: list | None,
           policy_types: tuple[str, ...] = ("Egress",)) -> dict:
        spec: dict[str, Any] = {"podSelector": selector, "policyTypes": list(policy_types)}
        if egress is not None:
            spec["egress"] = egress
        return {"kind": "NetworkPolicy", "metadata": {"name": name}, "spec": spec}

    dns_rule = {
        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
        "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}}}],
    }
    deny = np("default-deny-all", {}, None, ("Ingress", "Egress"))
    allow_dns = np("allow-dns", {}, [dns_rule])

    def fails(docs: list[dict]) -> list[str]:
        return check_docs(docs)[1]

    # THE regression: the two blanket policies present in every app overlay must
    # NOT cover anything. Before 2026-09-09 each one short-circuited the whole run.
    assert len(fails([job("lonely-job"), deny, allow_dns])) == 1, (
        "default-deny-all + allow-dns must not count as egress coverage"
    )
    assert fails([job("lonely-job"), deny]) and fails([job("lonely-job"), allow_dns]), (
        "each blanket policy must be non-covering on its own"
    )

    # An Ingress-only policy is not egress coverage (allow-prometheus-scrape shape).
    assert fails([job("lonely-job"), np("allow-prometheus-scrape", {}, None, ("Ingress",))]), (
        "Ingress-only policy must not count"
    )

    # Capability label -- how most Job/CronJob pods actually get egress (25e3f928a).
    pg = np("allow-postgres-access-egress", {"matchLabels": {"postgres-access": "true"}},
            [{"to": [{"podSelector": {"matchLabels": {"cnpg.io/cluster": "chepb-postgres"}}}],
              "ports": [{"protocol": "TCP", "port": 5432}]}])
    assert not fails([job("chepb-cleanup-sessions", **{"postgres-access": "true"}), deny, allow_dns, pg]), (
        "capability-label coverage must count -- matching on app alone floods false positives"
    )
    assert fails([job("chepb-cleanup-sessions"), deny, allow_dns, pg]), (
        "a pod without the capability label must not be covered by that policy"
    )

    # app label policy (allow-keycloak-config-cli-egress shape) still counts.
    app_np = np("allow-keycloak-config-cli-egress", {"matchLabels": {"app": "chepb-keycloak-config-cli"}},
                [{"ports": [{"protocol": "TCP", "port": 8080}]}])
    assert not fails([job("chepb-keycloak-config-cli"), deny, allow_dns, app_np])

    # matchExpressions are honoured in both directions.
    expr_np = np("allow-some", {"matchExpressions": [{"key": "app", "operator": "In", "values": ["a"]}]},
                 [{"ports": [{"protocol": "TCP", "port": 443}]}])
    assert not fails([job("a"), expr_np])
    assert fails([job("b"), deny, expr_np])

    # An empty podSelector policy that grants real egress DOES cover
    # (langfuse-allow-intra-namespace shape) -- the sentinel was wrong about
    # *which* blanket policies count, not that none ever can.
    intra = np("allow-intra-namespace", {}, [{"to": [{"podSelector": {}}]}])
    assert not fails([job("x"), deny, allow_dns, intra])

    # ...but only inside its own namespace. This is the second half of the
    # vacuity: argocd's allow-egress-intra-namespace and langfuse's are exactly
    # this shape, and a namespace-blind scan let them cover every chepb workload.
    foreign = dict(intra)
    foreign["metadata"] = {"name": "argocd-allow-egress-intra-namespace", "namespace": "argocd"}
    chepb_job = job("x")
    chepb_job["metadata"] = {"name": "x", "namespace": "chepb"}
    assert fails([chepb_job, deny, foreign]), (
        "a blanket policy from another namespace must not cover this pod"
    )

    # CiliumNetworkPolicy: stale-job-reaper's only egress policy. No policyTypes,
    # endpointSelector instead of podSelector, toEntities with no port restriction.
    cnp = {
        "kind": "CiliumNetworkPolicy",
        "metadata": {"name": "allow-stale-job-reaper-apiserver"},
        "spec": {
            "endpointSelector": {"matchLabels": {"app": "stale-job-reaper"}},
            "egress": [{"toEntities": ["kube-apiserver"]},
                       {"toCIDR": ["10.43.0.1/32"],
                        "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]}],
        },
    }
    assert not fails([job("stale-job-reaper"), deny, allow_dns, cnp]), (
        "CiliumNetworkPolicy egress must count"
    )
    # A Cilium policy whose only rule is DNS-shaped must not count.
    cnp_dns = {
        "kind": "CiliumNetworkPolicy",
        "metadata": {"name": "cilium-dns-only"},
        "spec": {
            "endpointSelector": {"matchLabels": {"app": "y"}},
            "egress": [{"toPorts": [{"ports": [{"port": "53", "protocol": "UDP"}]}]}],
        },
    }
    assert fails([job("y"), deny, cnp_dns]), "Cilium DNS-only policy must not count"

    # Port predicate edges.
    assert rule_opens_beyond_dns({}), "no port restriction opens every port"
    assert rule_opens_beyond_dns({"ports": [{"port": 53}, {"port": 443}]}), "53 + 443 is beyond DNS"
    assert not rule_opens_beyond_dns({"ports": [{"port": "53"}]}), "string '53' is still DNS"
    assert rule_opens_beyond_dns({"ports": [{"port": 53, "endPort": 100}]}), "53..100 reaches past DNS"
    assert not policy_grants_egress([]), "no egress rules grants nothing"

    # CronJob templates nest one level deeper and must be checked too.
    cronjob = {
        "kind": "CronJob",
        "metadata": {"name": "chepb-kg-audit"},
        "spec": {"jobTemplate": {"spec": {"template": {"metadata": {"labels": {"app": "chepb-kg-audit"}}}}}},
    }
    assert fails([cronjob, deny, allow_dns]), "CronJob pod templates must be checked"

    # A pod template with no app label is reported, never silently skipped.
    unlabelled = {"kind": "Job", "metadata": {"name": "no-app-label"},
                  "spec": {"template": {"metadata": {"labels": {}}}}}
    assert any("no-app-label" in f for f in fails([unlabelled, deny])), (
        "a workload without an app label must still be checked"
    )

    # A job that never dials may say so. A fake internet-egress label is the wrong fix:
    # the pull is the kubelet's, and the annotation must not launder a pod that already
    # has a real policy.
    OPT_OUT.declarations.clear()
    OPT_OUT.hits.clear()
    quiet = job("pulls-only")
    quiet["spec"]["template"]["metadata"]["annotations"] = {NO_POD_EGRESS: "kubelet-pulls-images"}
    assert not fails([quiet, deny, allow_dns]), "explicit no-pod-egress must cover a job with no policy"
    assert OPT_OUT.problems() == [], "a used no-pod-egress annotation must not be reported stale"
    blank = job("blank-ann")
    blank["spec"]["template"]["metadata"]["annotations"] = {NO_POD_EGRESS: "  "}
    assert fails([blank, deny, allow_dns]), "a blank no-pod-egress annotation must not cover"

    OPT_OUT.declarations.clear()
    OPT_OUT.hits.clear()
    both = job("already-covered", **{"postgres-access": "true"})
    both["spec"]["template"]["metadata"]["annotations"] = {NO_POD_EGRESS: "kubelet-pulls-images"}
    assert not fails([both, deny, allow_dns, pg]), "a real policy still covers the pod"
    assert OPT_OUT.problems(), "no-pod-egress on an already-covered job must be reported unused"
    OPT_OUT.declarations.clear()
    OPT_OUT.hits.clear()

    print(f"[{SCRIPT_NAME}] selftest OK")
    return 0


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    if "--selftest" in sys.argv[1:]:
        return _selftest()

    overlays = sys.argv[1:] or DEFAULT_OVERLAYS
    failed = False

    for overlay in overlays:
        info(f"Scanning Job/CronJob egress coverage in {overlay} ...")
        covered, failures = check_overlay(overlay)
        if not covered and not failures:
            info("  No Job/CronJob found -- nothing to check.")
            continue
        for line in covered:
            info(line)
        for line in failures:
            error(line)
        failed = failed or bool(failures)

    if failed:
        error(
            "Some Job/CronJob pods have no egress NetworkPolicy. Give the pod the "
            "capability label for the service it dials (postgres-access, valkey-access, "
            "internet-egress, ...), add an NP to the overlay's network/ directory, "
            f"or set {NO_POD_EGRESS} when the containers never dial."
        )
    opt = OPT_OUT.report()
    if failed:
        return 1
    if opt:
        return opt
    info("All Job/CronJob pods are covered by an egress NetworkPolicy. ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
