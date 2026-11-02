#!/usr/bin/env python3
"""
check-staging-environment-override.py

Invariant: every base CronJob/Job whose pod template hardcodes
`env: [{name: ENVIRONMENT, value: production}]` must have a staging overlay
patch that (a) is registered in apps/overlays/staging/kustomization.yaml's
`patches:` list with a matching target kind+name, and (b) itself overrides
ENVIRONMENT to a non-production value.

2026-07-16 incident: chepb-cleanup-sessions had no such patch. Its staging pod
ran with ENVIRONMENT=production, which made Settings() require NEO4J_PASSWORD
(a production-only secret key; Neo4j has since been retired) -- BackoffLimitExceeded for 7+ days before
anyone noticed (fixed in MR !3876). Every sibling sync/backfill CronJob already
had this override; cleanup-sessions was the one silent gap. This check makes
that class of gap fail CI instead of failing quietly in staging.

Usage (from repo root):
  python3 infra/delivery/scripts/check-staging-environment-override.py [<k8s-dir>]
  python3 infra/delivery/scripts/check-staging-environment-override.py --selftest

Exit 0: every hardcoded-production workload has an effective staging override.
Exit 1: at least one is missing or ineffective.
Dependencies: python3 + pyyaml
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml
from _np_manifest_lib import load_all_docs, pod_template

SCRIPT_NAME = "check-staging-environment-override"


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


def environment_value(doc: dict) -> str | None:
    """Return the literal ENVIRONMENT env value from the first container that sets it, else None."""
    tmpl = pod_template(doc) or {}
    containers = ((tmpl.get("spec") or {}).get("containers")) or []
    for container in containers:
        for env in container.get("env") or []:
            if env.get("name") == "ENVIRONMENT" and "value" in env:
                return env.get("value")
    return None


def hardcodes_production(doc: dict) -> bool:
    return doc.get("kind") in ("CronJob", "Job") and environment_value(doc) == "production"


def staging_patch_targets(staging_dir: Path) -> dict[tuple[str, str], Path]:
    """Parse the staging kustomization.yaml patches: list -> {(kind, name): patch_file}."""
    kustomization = staging_dir / "kustomization.yaml"
    doc = yaml.safe_load(kustomization.read_text(encoding="utf-8"))
    targets: dict[tuple[str, str], Path] = {}
    for patch in doc.get("patches") or []:
        path = patch.get("path")
        target = patch.get("target") or {}
        kind, name = target.get("kind"), target.get("name")
        if path and kind and name:
            targets[(kind, name)] = staging_dir / path
    return targets


def patch_overrides_environment(patch_path: Path) -> bool:
    if not patch_path.is_file():
        return False
    doc = yaml.safe_load(patch_path.read_text(encoding="utf-8"))
    value = environment_value(doc or {})
    return value is not None and value != "production"


def main() -> int:
    k8s_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "infra/k8s")
    staging_dir = k8s_dir / "apps" / "overlays" / "staging"

    info(f"Scanning base workloads under {k8s_dir} for hardcoded ENVIRONMENT=production ...")
    prod_hardcoded = [d for d in load_all_docs(str(k8s_dir / "apps" / "base")) if hardcodes_production(d)]
    if not prod_hardcoded:
        info("No base workload hardcodes ENVIRONMENT=production -- nothing to check.")
        return 0

    targets = staging_patch_targets(staging_dir)

    failed = False
    for doc in sorted(prod_hardcoded, key=lambda d: (d.get("metadata") or {}).get("name", "")):
        kind, name = doc["kind"], (doc.get("metadata") or {}).get("name", "<unnamed>")
        patch_path = targets.get((kind, name))
        if patch_path is None:
            failed = True
            error(
                f"  ✗ {kind}/{name}: hardcodes ENVIRONMENT=production, no staging patch registered "
                f"in {staging_dir / 'kustomization.yaml'} -- staging pod will run as production."
            )
        elif not patch_overrides_environment(patch_path):
            failed = True
            error(
                f"  ✗ {kind}/{name}: staging patch {patch_path} is registered but does not "
                f"override ENVIRONMENT away from production."
            )
        else:
            info(f"  ✓ {kind}/{name} -- staging override in {patch_path.name}")

    if failed:
        error("Some workloads will run with ENVIRONMENT=production on staging. See infra/delivery/scripts/check-staging-environment-override.py docstring.")
        return 1

    info("All hardcoded-production workloads have an effective staging override. ✓")
    return 0


def _selftest() -> int:
    import tempfile

    cronjob = {"kind": "CronJob", "metadata": {"name": "x"}, "spec": {"jobTemplate": {"spec": {"template": {"spec": {"containers": [{"env": [{"name": "ENVIRONMENT", "value": "production"}]}]}}}}}}
    assert hardcodes_production(cronjob)
    assert not hardcodes_production({"kind": "CronJob", "metadata": {"name": "y"}, "spec": {}})
    job = {"kind": "Job", "spec": {"template": {"spec": {"containers": [{"env": [{"name": "ENVIRONMENT", "value": "production"}]}]}}}}
    assert hardcodes_production(job), "Job (not just CronJob) must also be checked"

    with tempfile.TemporaryDirectory() as d:
        staging = Path(d) / "apps" / "overlays" / "staging"
        (staging / "patches").mkdir(parents=True)
        (staging / "kustomization.yaml").write_text(
            "patches:\n"
            "  - path: patches/patch-x.yaml\n"
            "    target: {kind: CronJob, name: x}\n"
        )
        (staging / "patches" / "patch-x.yaml").write_text(
            "kind: CronJob\nmetadata:\n  name: x\n"
            "spec:\n  jobTemplate:\n    spec:\n      template:\n        spec:\n"
            "          containers:\n            - env:\n                - name: ENVIRONMENT\n                  value: staging\n"
        )
        targets = staging_patch_targets(staging)
        assert targets == {("CronJob", "x"): staging / "patches" / "patch-x.yaml"}
        assert patch_overrides_environment(targets[("CronJob", "x")])
        assert not patch_overrides_environment(staging / "patches" / "does-not-exist.yaml")

    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    sys.exit(main())
