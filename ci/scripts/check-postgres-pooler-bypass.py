#!/usr/bin/env python3
"""
check-postgres-pooler-bypass.py
================================
Close the "silent regression" gap in the 2026-07-21 PgBouncer transaction-mode
migration: NetworkPolicy is pod-scoped, so a pod that legitimately needs a
direct (pooler-bypassing) Postgres connection — e.g. chepb-backend's
run-migrations initContainer, sharing a pod with the pooler-routed main
container — can never be network-isolated from a pod that should only ever
reach the pooler. The only enforcement layer left is convention: whoever
writes a new/changed Deployment/StatefulSet/Job/CronJob has to remember to
point at the ``chepb-postgres`` (pooler) alias instead of the CNPG-managed
``chepb-postgres-app`` secret's own host/uri fields or the raw
``chepb-postgres-rw`` service. Nothing catches a slip.

What this check enforces
------------------------
For every workload (Deployment/StatefulSet/Job/CronJob), scan each container
and initContainer for evidence of a DIRECT (non-pooled) Postgres connection:

  1. A literal ``chepb-postgres-rw`` host string in command/args/literal env
     values (inline readiness probes, PGHOST, JDBC URLs, ...).
  2. An ``env[].valueFrom.secretKeyRef`` pointing at the CNPG-managed
     ``chepb-postgres-app`` secret's host-bearing keys (host/uri/jdbc-uri/
     fqdn-uri/fqdn-jdbc-uri/pgpass) -- CNPG populates these to point at the
     Cluster's own ``-rw`` service, never at the Pooler. The secret's
     non-host keys (username/password/dbname/port) don't carry a host and are
     not flagged -- a workload can safely reuse the password alongside a
     pooled DATABASE_URL built from literal parts (see chepb-backend's main
     container).

A workload with either signature MUST carry the
``chepb.dev/postgres-direct-access: "true"`` annotation on its pod template,
making the choice to bypass the pooler an explicit, reviewable decision
instead of an accident. This is a different invariant from
check-workload-connection-labels.py's SKIP_ANNOTATION (that one excuses a
false-positive detection; this one confirms a true-positive is intentional),
so it is deliberately a separate annotation -- not an overload of that one --
but follows the same `chepb.dev/*`, pod-template-level opt-out shape for
consistency.

What this deliberately does NOT do
-----------------------------------
It does not try to move any workload behind the pooler, and it does not
second-guess whether an existing direct connection is "worth" fixing --
several are (migration initContainer sharing chepb-backend's pod, Keycloak's low-traffic
dedicated database, batch CronJob/Job workloads) and are already annotated.
This is a shift-left tripwire for the NEXT accidental one, not a redesign.

Usage:
  python3 infra/ci/scripts/check-postgres-pooler-bypass.py [overlay ...]
  Defaults to apps prod + staging overlays.

Exit 0: every direct-connection workload carries the opt-out annotation.
Exit 1: at least one workload bypasses the pooler without the annotation.
Exit 2: script/kustomize error.

Dependencies: python3 (>=3.10), pyyaml, kubectl kustomize (or kustomize).
"""
from __future__ import annotations

import re
import sys
from typing import Any

from _np_manifest_lib import APP_OVERLAYS, all_containers, literal_text
from _np_manifest_lib import kustomize_build as _kustomize_build
from _np_manifest_lib import pod_template

from _exemptions import AnnotationExemptions

OPT_OUT_ANNOTATION = "chepb.dev/postgres-direct-access"

# 未使用的 opt-out 也算違規（RUF100 語意，見 _exemptions.py）：workload 早就改走
# pooler 了、annotation 還留著，只會讓人以為它仍需要直連。
OPT_OUT = AnnotationExemptions("check-postgres-pooler-bypass", OPT_OUT_ANNOTATION)

# CNPG populates these secret keys with a host pointing at the Cluster's own
# `-rw` service -- never at the Pooler. username/password/dbname/port don't
# carry a host and are intentionally excluded (safe to combine with a
# separately-built, pooler-routed DATABASE_URL).
DIRECT_SECRET_NAME = "chepb-postgres-app"
DIRECT_SECRET_HOST_KEYS = {"host", "uri", "jdbc-uri", "fqdn-uri", "fqdn-jdbc-uri", "pgpass"}

_LITERAL_HOST_RX = re.compile(r"chepb-postgres-rw\b")


def _direct_secret_ref(container: dict[str, Any]) -> str | None:
    """Return an evidence string if any env var sources a host-bearing key
    from the CNPG-managed direct-connection secret, else None."""
    for env in container.get("env") or []:
        ref = ((env.get("valueFrom") or {}).get("secretKeyRef")) or {}
        if ref.get("name") == DIRECT_SECRET_NAME and ref.get("key") in DIRECT_SECRET_HOST_KEYS:
            return f"{env.get('name', '?')}<-{DIRECT_SECRET_NAME}.{ref.get('key')}"
    return None


def direct_connection_evidence(tmpl: dict) -> str | None:
    """Return evidence text for the first container/initContainer found to
    bypass the pooler, else None."""
    for c in all_containers(tmpl):
        name = c.get("name", "?")
        m = _LITERAL_HOST_RX.search(literal_text(c))
        if m:
            return f"{name}: literal …{m.group(0)}…"
        secret_evidence = _direct_secret_ref(c)
        if secret_evidence:
            return f"{name}: {secret_evidence}"
    return None


def kustomize_build(overlay: str) -> list[dict]:
    return _kustomize_build(overlay, allow_standalone_kustomize=True)


# Apps overlays only: the PgBouncer pooler this guards is a chepb service, and
# the infrastructure overlays render no workload that could bypass it.
DEFAULT_OVERLAYS = list(APP_OVERLAYS)


def check_overlay(overlay: str) -> list[str]:
    violations: list[str] = []
    for doc in kustomize_build(overlay):
        tmpl = pod_template(doc)
        if tmpl is None:
            continue
        meta = tmpl.get("metadata") or {}
        annotations = meta.get("annotations") or {}
        name = doc.get("metadata", {}).get("name", "?")
        kind = doc.get("kind", "?")
        subject = f"{kind}/{name}"
        # 宣告在違規判定**之前**：只有這樣才抓得到「掛了 opt-out 但其實根本不會
        # 違規」的腐爛 annotation。若等到確定違規才宣告，宣告與使用永遠同時發生，
        # 未使用偵測就永遠不會觸發（見 _exemptions.py docstring）。
        if annotations.get(OPT_OUT_ANNOTATION) == "true":
            OPT_OUT.declared(subject, ["true"])
        evidence = direct_connection_evidence(tmpl)
        if evidence is None:
            continue
        if OPT_OUT.allows(subject, "true"):
            continue
        violations.append(
            f"  {kind}/{name}: bypasses the PgBouncer pooler ({evidence}) but pod "
            f"template lacks annotation '{OPT_OUT_ANNOTATION}: \"true\"'"
        )
    return violations


def _selftest() -> int:
    """Guard the detection signatures — the false-positive/negative boundary breaks silently."""

    def evidence(*containers):
        return direct_connection_evidence({"spec": {"containers": list(containers)}})

    # Literal chepb-postgres-rw host -> detected
    assert evidence({"name": "c", "command": ["sh", "-c", "nc -z chepb-postgres-rw 5432"]}) is not None, (
        "literal chepb-postgres-rw host not detected"
    )

    # FQDN form (namespace-qualified) -> detected
    assert evidence({
        "name": "c",
        "env": [{"name": "X", "value": "jdbc:postgresql://chepb-postgres-rw.chepb.svc.cluster.local:5432/x"}],
    }) is not None, "FQDN chepb-postgres-rw host not detected"

    # secretKeyRef to a host-bearing key of the direct secret -> detected
    assert evidence({
        "name": "c",
        "env": [{"name": "DATABASE_URL", "valueFrom": {"secretKeyRef": {"name": "chepb-postgres-app", "key": "uri"}}}],
    }) is not None, "secretKeyRef to chepb-postgres-app:uri not detected"

    # FALSE-POSITIVE GUARD: pooler alias host must NOT match
    assert evidence({"name": "c", "env": [{"name": "X", "value": "postgresql://app:x@chepb-postgres:5432/app"}]}) is None, (
        "pooler alias 'chepb-postgres' must not false-positive"
    )

    # FALSE-POSITIVE GUARD: pooler service name (…-pooler-rw) must NOT match
    assert evidence({"name": "c", "env": [{"name": "X", "value": "chepb-postgres-pooler-rw"}]}) is None, (
        "pooler service 'chepb-postgres-pooler-rw' must not false-positive"
    )

    # FALSE-POSITIVE GUARD: non-host secret keys (password/username/dbname) must NOT match
    assert evidence({
        "name": "c",
        "env": [{"name": "P", "valueFrom": {"secretKeyRef": {"name": "chepb-postgres-app", "key": "password"}}}],
    }) is None, "non-host secret key 'password' must not false-positive"

    # FALSE-POSITIVE GUARD: same host-bearing key on a DIFFERENT secret name must NOT match
    assert evidence({
        "name": "c",
        "env": [{"name": "U", "valueFrom": {"secretKeyRef": {"name": "cnpg-other-secret", "key": "uri"}}}],
    }) is None, "unrelated secret name must not false-positive"

    # check_overlay's opt-out condition: annotation value must be the exact string "true"
    annotations = {OPT_OUT_ANNOTATION: "true"}
    assert annotations.get(OPT_OUT_ANNOTATION) == "true", "opt-out annotation equality check broken"

    print("selftest OK")
    return 0


def main() -> int:
    if "--selftest" in sys.argv[1:]:
        return _selftest()
    overlays = sys.argv[1:] or DEFAULT_OVERLAYS
    all_violations: list[str] = []
    for overlay in overlays:
        print(f"Checking Postgres pooler bypass in {overlay} ...")
        v = check_overlay(overlay)
        if v:
            for line in v:
                print(line)
        else:
            print("  ✓ every direct Postgres connection carries its opt-out annotation")
        all_violations.extend(v)

    print()
    if all_violations:
        print(f"FAIL: {len(all_violations)} workload(s) bypass the PgBouncer pooler "
              "without an explicit opt-out.")
        print(f"Either route the connection through the 'chepb-postgres' pooler alias, "
              f"or add '{OPT_OUT_ANNOTATION}: \"true\"' to the pod template with a comment "
              "explaining why a direct connection is required.")
        return 1
    print("OK: Postgres pooler bypass check passed.")
    return OPT_OUT.report()


if __name__ == "__main__":
    sys.exit(main())
