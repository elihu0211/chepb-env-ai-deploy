#!/usr/bin/env python3
"""
check-staging-quota-headroom.py

Derives the chepb-staging ResourceQuota hard values from the rendered manifests
and the capacity profile, and fails when the committed ones differ:

  chepb-staging-quota        services (PriorityClass NotIn [chepb-staging-batch])
                             hard = steady + largest rolling-update surge ≤ node budget
  chepb-staging-batch-quota  batch (PriorityClass In [chepb-staging-batch])
                             hard = peak concurrent CronJob start (opportunistic)
    steady       every long-running pod producer at HPA maxReplicas — Deployment,
                 StatefulSet, DaemonSet **and** CNPG Cluster/Pooler
    node budget  allocatable − systemSlack − siblingSteady

Nothing here is hand-tuned any more. The previous revision asked a human to keep
`changeBudget` and `hard` in a capacity profile in sync with the workloads, and
both inputs silently went stale:

  * steady counted Deployment/StatefulSet only, so CNPG's chepb-postgres
    (2 CPU / 2Gi, in this very namespace) never appeared — the gate printed
    ~2 CPU less than the namespace actually held;
  * cpuChangeBudget was the constant 2, while chepb-embedding's rolling update
    (replicas 1, maxSurge 1) needed a whole 4-CPU surge pod.

Result on 2026-09-22: `pods "chepb-embedding-…" is forbidden: exceeded quota`,
ProgressDeadlineExceeded, Argo Degraded, and staging pinned to a stale embedding
image — with this gate green the whole time. Deriving the terms from the same
render that produces the quota is what stops that recurring, not a bigger number.

Why two quotas: a surge pod the quota rejects deadlocks its Deployment
permanently (the old ReplicaSet keeps serving and Argo sits at Degraded), while a
Job pod the quota rejects is retried by its controller. One shared quota let
anything outside the render — ad-hoc golden-eval Jobs — eat the surge headroom
(prod, 2026-09-29). Split by PriorityClass, batch cannot reach it at all.

Scope: **namespace only** (`chepb-staging`). Node-level headroom against the other
namespaces on the shared node lives in infra/k8s/capacity/staging-server.yaml.

Also forbids ResourceQuota hard limits.memory / limits.cpu on staging: limits >>
requests, so a limits hard is a permanent +Gi treadmill and an Argo FailedCreate
deadlock. Capacity is governed by requests; container limits remain for OOM /
CFS bounds only.

Usage (from repo root):
  python3 infra/delivery/scripts/check-staging-quota-headroom.py
  python3 infra/delivery/scripts/check-staging-quota-headroom.py --write   # apply derived hard
  python3 infra/delivery/scripts/check-staging-quota-headroom.py --selftest

Exit 0: committed hard equals the derived hard.
Exit 1: drift, missing quota, or kustomize/render failure.
Dependencies: python3 + pyyaml; `kustomize` on PATH (or KUSTOMIZE env).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _paths import K8S  # noqa: E402


SCRIPT_NAME = "check-staging-quota-headroom"
OVERLAY = K8S / "apps/overlays/staging"
INFRA_OVERLAY = K8S / "infrastructure/overlays/staging"
QUOTA = K8S / "apps/overlays/staging/resourcequota.yaml"
PROFILE = K8S / "capacity/staging-server.yaml"
QUOTA_NAME = "chepb-staging-quota"
BATCH_QUOTA_NAME = "chepb-staging-batch-quota"
BATCH_CLASS = "chepb-staging-batch"
NAMESPACE = "chepb-staging"

sys.path.insert(0, str(Path(__file__).parent))
import yaml  # noqa: E402

from _capacity_manifest_lib import (  # noqa: E402
    apply_derived_values,
    check_split_quotas,
    container_memory_limits,
    derive_quota,
    fmt_gi,
    format_derivation,
    hpa_max_replicas,
    load_docs,
    parse_cpu,
    parse_mem,
    pod_template_spec,
    set_quota_hard,
    cpu_bound_total,
    deployment_cpu_limit,
    embedding_runtime,
    unsuspended_heavy_cron_cpu,
)


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


def node_budget(repo_root: Path) -> tuple[float, int]:
    """What chepb-staging may reserve: allocatable − systemSlack − siblingSteady."""
    spec = yaml.safe_load((repo_root / PROFILE).read_text())["spec"]
    alloc, slack, siblings = spec["allocatable"], spec["systemSlack"], spec["siblingSteady"]
    alloc_cpu = os.environ.get("CHEPB_NODE_ALLOCATABLE_CPU", alloc["cpu"])
    alloc_mem = os.environ.get("CHEPB_NODE_ALLOCATABLE_MEM", alloc["memory"])
    cpu = parse_cpu(alloc_cpu) - parse_cpu(slack["cpu"]) - parse_cpu(siblings["cpu"])
    mem = parse_mem(alloc_mem) - parse_mem(slack["memory"]) - parse_mem(siblings["memory"])
    return cpu, mem


def informational_limits(docs: list[dict]) -> None:
    hpa = hpa_max_replicas(docs)
    rows = []
    for doc in docs:
        kind = doc.get("kind")
        if kind not in ("Deployment", "StatefulSet"):
            continue
        name = (doc.get("metadata") or {}).get("name") or ""
        reps = int((doc.get("spec") or {}).get("replicas") or 1)
        reps = max(reps, hpa.get((kind, name), reps))
        per = container_memory_limits(pod_template_spec(doc) or {})
        if per:
            rows.append((reps * per, f"{kind}/{name}", reps))
    rows.sort(reverse=True)
    info(f"limits: informational HPA-max sum={fmt_gi(sum(r[0] for r in rows))} (not quota-tracked)")
    for total, name, reps in rows[:6]:
        info(f"    {fmt_gi(total):>9}  {name}  reps={reps}")


def evaluate(docs: list[dict], node_cpu: float, node_mem: int, alloc_cpu: float | None = None) -> tuple[int, dict]:
    derived = derive_quota(docs, NAMESPACE, node_cpu=node_cpu, node_mem=node_mem)
    for line in format_derivation(derived):
        info(line)
    errors = check_split_quotas(
        docs, derived, services=QUOTA_NAME, batch=BATCH_QUOTA_NAME, batch_class=BATCH_CLASS
    )
    for e in errors:
        error(e)
    if errors:
        error(f"Run `{SCRIPT_NAME}.py --write` for derived-value drift (it updates {QUOTA} and {PROFILE}).")
        return 1, derived
    info("OK: services / batch quotas match the derivation, services fit the node budget")
    informational_limits(docs)
    if alloc_cpu is not None and (msg := _cpu_bound_error(docs, alloc_cpu)):
        error(msg)
        return 1, derived
    return 0, derived


def _cpu_bound_error(docs: list[dict], alloc_cpu: float) -> str | None:
    _reps, budget, resolved, capacity_max = embedding_runtime(docs, NAMESPACE)
    if not resolved or budget is None:
        return None
    worker_reps, worker_cpu = deployment_cpu_limit(docs, NAMESPACE, "chepb-parse-worker")
    cron_rows = unsuspended_heavy_cron_cpu(docs, namespace=NAMESPACE)
    cron_cpu = sum(cpu_v for _, cpu_v in cron_rows)
    runnable = cpu_bound_total(parse_cpu(budget), capacity_max, worker_reps, worker_cpu, cron_cpu)
    cron_desc = ", ".join(f"{name} {cpu_v:g}" for name, cpu_v in cron_rows) or "none"
    info(
        f"cpu-bound: embedding ({parse_cpu(budget):g} − 1) + {capacity_max} + parse-worker {worker_reps} × {worker_cpu:g} "
        f"+ heavy-crons {cron_cpu:g} ({cron_desc}) = {runnable:g} vs allocatable.cpu={alloc_cpu}"
    )
    if runnable > alloc_cpu + 1e-6:
        return (
            f"embedding inference threads + parse-worker CPU limits + heavy crons = {runnable:g} > "
            f"allocatable.cpu={alloc_cpu} — parsing would contend with online rerank/embedding; "
            "lower worker replicas × limits.cpu (limits.cpu ≥ 2: the page pool deadlocks at size 1), "
            "EMBEDDING_THREAD_BUDGET, or keep the heavy CronJob suspended"
        )
    info("OK: embedding inference threads + parse worker CPU fit allocatable.cpu")
    return None


def write_derived(repo_root: Path, derived: dict) -> None:
    """Apply the derived hards to the quota manifest and the capacity profile."""
    set_quota_hard(
        repo_root / QUOTA,
        {
            QUOTA_NAME: {
                "requests.memory": f"{derived['hard_mem_gi']}Gi",
                "requests.cpu": f'"{derived["hard_cpu"]}"',
            },
            BATCH_QUOTA_NAME: {
                "requests.memory": f"{derived['batch_mem_gi']}Gi",
                "requests.cpu": f'"{derived["batch_cpu"]}"',
            },
        },
    )
    apply_derived_values(
        repo_root / PROFILE,
        [
            (r"^(\s*requestsMemory:\s*)\S+$", rf"\g<1>{derived['hard_mem_gi']}Gi"),
            (r"^(\s*requestsCpu:\s*)\S+$", rf'\g<1>"{derived["hard_cpu"]}"'),
            (r"^(\s*batchRequestsMemory:\s*)\S+$", rf"\g<1>{derived['batch_mem_gi']}Gi"),
            (r"^(\s*batchRequestsCpu:\s*)\S+$", rf'\g<1>"{derived["batch_cpu"]}"'),
        ],
    )
    info(f"wrote derived hard into {QUOTA} and {PROFILE}")


def _kustomize_build(repo_root: Path, overlay: Path) -> str:
    if not overlay.is_dir():
        raise FileNotFoundError(f"missing overlay: {overlay}")
    kustomize = os.environ.get("KUSTOMIZE", "kustomize")
    proc = subprocess.run(
        [kustomize, "build", "--enable-helm", str(overlay)],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"kustomize build {overlay} failed ({proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout


def render_overlay(repo_root: Path) -> str:
    """Apps + infra staging overlays — both land in the same namespace ResourceQuota."""
    apps = _kustomize_build(repo_root, repo_root / OVERLAY)
    infra = _kustomize_build(repo_root, repo_root / INFRA_OVERLAY)
    return apps + "\n---\n" + infra


_SELFTEST = """
apiVersion: scheduling.k8s.io/v1
kind: PriorityClass
metadata:
  name: chepb-staging-batch
value: -10
preemptionPolicy: Never
---
apiVersion: v1
kind: ResourceQuota
metadata:
  name: chepb-staging-quota
spec:
  hard:
    requests.memory: 9Gi
    requests.cpu: "7"
  scopeSelector:
    matchExpressions:
      - {scopeName: PriorityClass, operator: NotIn, values: ["chepb-staging-batch"]}
---
apiVersion: v1
kind: ResourceQuota
metadata:
  name: chepb-staging-batch-quota
spec:
  hard:
    requests.memory: 0Gi
    requests.cpu: "0"
  scopeSelector:
    matchExpressions:
      - {scopeName: PriorityClass, operator: In, values: ["chepb-staging-batch"]}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: big
spec:
  replicas: 1
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  template:
    spec:
      containers:
        - name: c
          resources:
            requests: {memory: 4Gi, cpu: "3"}
---
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: pg
spec:
  instances: 1
  resources:
    requests: {memory: 1Gi, cpu: "1"}
"""


def selftest() -> int:
    docs = load_docs(_SELFTEST)
    cpu, mem = 14.0, 12 * 1024**3
    d = derive_quota(docs, NAMESPACE, node_cpu=cpu, node_mem=mem)
    # services = 4Gi+1Gi steady + 4Gi surge / 4+3 CPU → 9Gi / 7 (CNPG must be in there);
    # batch = CronJob peak, none here → 0Gi / 0.
    if (d["hard_mem_gi"], d["hard_cpu"], d["batch_mem_gi"], d["batch_cpu"]) != (9, 7, 0, 0):
        error(f"selftest: derived {d['hard_mem_gi']}Gi/{d['hard_cpu']} + {d['batch_mem_gi']}Gi/{d['batch_cpu']}")
        return 1
    if evaluate(docs, cpu, mem)[0] != 0:
        error("selftest: expected the matching quotas to pass")
        return 1
    drifted = load_docs(_SELFTEST.replace('requests.cpu: "7"\n  scopeSelector:\n    matchExpressions:\n      - {scopeName: PriorityClass, operator: NotIn', 'requests.cpu: "6"\n  scopeSelector:\n    matchExpressions:\n      - {scopeName: PriorityClass, operator: NotIn'))
    if evaluate(drifted, cpu, mem)[0] == 0:
        error("selftest: expected drifted services requests.cpu to fail")
        return 1
    no_cnpg = [doc for doc in docs if doc.get("kind") != "Cluster"]
    if derive_quota(no_cnpg, NAMESPACE, node_cpu=cpu, node_mem=mem)["hard_cpu"] != 6:
        error("selftest: dropping the CNPG Cluster must lower the derived CPU hard")
        return 1
    with_limits = load_docs(_SELFTEST.replace("    requests.memory: 9Gi\n", "    requests.memory: 9Gi\n    limits.cpu: \"9\"\n"))
    if evaluate(with_limits, cpu, mem)[0] == 0:
        error("selftest: expected limits.cpu hard to be rejected")
        return 1
    info("selftest OK")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--write", action="store_true", help="apply the derived hard values")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()

    repo_root = Path(args.repo_root).resolve()
    info(f"rendering {OVERLAY} + {INFRA_OVERLAY} …")
    try:
        docs = load_docs(render_overlay(repo_root))
    except (OSError, RuntimeError) as exc:
        error(str(exc))
        return 1
    node_cpu, node_mem = node_budget(repo_root)
    spec = yaml.safe_load((repo_root / PROFILE).read_text())["spec"]
    alloc_cpu = parse_cpu(os.environ.get("CHEPB_NODE_ALLOCATABLE_CPU", spec["allocatable"]["cpu"]))
    rc, derived = evaluate(docs, node_cpu, node_mem, alloc_cpu)
    if rc and args.write:
        write_derived(repo_root, derived)
        return 0
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
