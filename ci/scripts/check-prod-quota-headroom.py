#!/usr/bin/env python3
"""
check-prod-quota-headroom.py

Prod (TWCC) namespace ResourceQuotas + cluster capacity profile gate.

  chepb-quota        (services, PriorityClass NotIn [chepb-prod-batch])
                     hard == steady + largest rolling-update surge  ≤ node budget
  chepb-batch-quota  (batch, PriorityClass In [chepb-prod-batch])
                     hard == peak concurrent CronJob start (opportunistic, see lib)
  every CronJob carries chepb-prod-batch; nothing else does
  no quota sets limits.memory / limits.cpu
  embedding.replicas ≤ floor(allocatable.cpu / coresPerForwardPass)
  EMBEDDING_THREAD_BUDGET ≤ allocatable.cpu  and  == profile.threadBudget
  (EMBEDDING_THREAD_BUDGET − 1) + gate capacity_max
      + Σ(parse-worker replicas × limits.cpu)
      + Σ(unsuspended CronJob limits.cpu, when that limit is ≥ 2)
      ≤ allocatable.cpu

node budget = allocatable − systemSlack − siblingSteady (the other namespaces on the
node), all from the capacity profile. The derivation and why the namespace is split
by class live in _capacity_manifest_lib.derive_quota: one shared quota let ad-hoc
golden-eval Jobs eat chepb-embedding's surge headroom on 2026-09-29, deadlocking the
rollout at ProgressDeadlineExceeded (Argo Degraded) while every gate stayed green.

The node-level figures stay hand-set on purpose: they describe the machine and its
neighbours, not chepb's workloads, and only move on vertical scale or when a sibling
namespace grows.

Capacity SSOT: capacity/twcc-prod.yaml

Usage:
  python3 ci/scripts/check-prod-quota-headroom.py
  python3 ci/scripts/check-prod-quota-headroom.py --write     # apply derived hard
  python3 ci/scripts/check-prod-quota-headroom.py --selftest
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPT_NAME = "check-prod-quota-headroom"
PROFILE = Path("capacity/twcc-prod.yaml")
OVERLAY = Path("apps/overlays/prod")
INFRA_OVERLAY = Path("infrastructure/overlays/prod")
QUOTA_NAME = "chepb-quota"
BATCH_QUOTA_NAME = "chepb-batch-quota"
BATCH_CLASS = "chepb-prod-batch"
NS = "chepb"
QUOTA = Path("infrastructure/base/namespace/resourcequota.yaml")
# 跟 embedding 同機搶核的 CPU 密集批次：知識庫解析 worker（Docling／OCR）。它的 limits.cpu 就是它燒得到的量
# （三個 replica × 3 核實測合計 8.5 核），見 apps/base/parse-worker/deployment.yaml。
PARSE_WORKER = ("Deployment", "chepb-parse-worker")


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


sys.path.insert(0, str(Path(__file__).parent))
from _capacity_manifest_lib import (  # noqa: E402
    check_split_quotas,
    container_memory_limits,
    derive_quota,
    format_derivation,
    fmt_gi,
    hpa_max_replicas,
    load_docs,
    parse_cpu,
    online_replicas,
    unsuspended_heavy_cron_cpu,
    parse_mem,
    pod_effective_requests,
    pod_template_spec,
    referenced_configmap_data,
    set_quota_hard,
    steady_workloads,
)


def load_profile(repo: Path) -> dict:
    raw = yaml.safe_load((repo / PROFILE).read_text())
    if not raw or raw.get("kind") != "ClusterCapacityProfile":
        raise ValueError(f"{PROFILE} must be kind ClusterCapacityProfile")
    return raw["spec"]


def hpa_max_by_target(docs: list[dict]) -> dict[tuple[str, str], int]:
    """autoscaler（HPA／KEDA ScaledObject）上限；與 staging 共用 _capacity_manifest_lib 的實作。"""
    return hpa_max_replicas(docs)


def in_chepb(d: dict) -> bool:
    ns = ((d.get("metadata") or {}).get("namespace")) or ""
    return ns in ("", NS)


def steady_hpa_max(docs: list[dict], *, limits: bool = False) -> tuple[int, list]:
    """Sum memory at HPA max over every pod producer in the chepb namespace.

    Requests use the quantity a ResourceQuota actually charges —
    max(sum(containers), max(initContainers)) — not the sum of both: the older
    helper double-counted any pod with a sizeable init container. CNPG
    Cluster/Pooler pods sit in the same namespace and quota as the Deployments,
    so they are counted here too; leaving them out is what let the staging
    profile drift under its real floor until a rolling update deadlocked on
    `exceeded quota` (see check-staging-quota-headroom.py).
    """
    hpa = hpa_max_by_target(docs)
    rows = []
    total = 0
    for d in docs:
        kind = d.get("kind")
        if not in_chepb(d):
            continue
        name = (d.get("metadata") or {}).get("name") or ""
        if kind in ("Deployment", "StatefulSet"):
            replicas = (d.get("spec") or {}).get("replicas")
            if replicas is None:
                replicas = 1
            replicas = int(replicas)
            if (kind, name) in hpa:
                replicas = max(replicas, hpa[(kind, name)])
            pod_spec = pod_template_spec(d) or {}
            per = (
                container_memory_limits(pod_spec)
                if limits
                else pod_effective_requests(pod_spec)[1]
            )
        elif limits:
            continue  # CNPG declares requests==limits; only the requests pass needs it
        else:
            cnpg = [
                (n, r, m)
                for n, r, _c, m in steady_workloads([d])
                if n.startswith(("Cluster/", "Pooler/"))
            ]
            if not cnpg:
                continue
            _n, replicas, per = cnpg[0]
        contrib = replicas * per
        total += contrib
        if contrib:
            rows.append((contrib, kind, name, replicas, per))
    rows.sort(reverse=True)
    return total, rows


def find_embedding(docs: list[dict]) -> tuple[int, str | None, bool, int]:
    """Return (replicas, thread_budget_from_cm_or_none, runtime_configmap_resolved, gate_capacity_max)."""
    reps = 0
    pod_spec = None
    for d in docs:
        if d.get("kind") != "Deployment":
            continue
        if (d.get("metadata") or {}).get("name") != "chepb-embedding":
            continue
        if not in_chepb(d):
            continue
        r = (d.get("spec") or {}).get("replicas")
        reps = 1 if r is None else int(r)
        pod_spec = pod_template_spec(d)
        break
    if pod_spec is None:
        return reps, None, False, 0
    data = referenced_configmap_data(docs, pod_spec, "chepb-embedding-runtime-config")
    if data is None:
        return reps, None, False, 0
    budget = str(data["EMBEDDING_THREAD_BUDGET"]).strip() if "EMBEDDING_THREAD_BUDGET" in data else None
    # 未設 _MAX 時容量就是上限（同 check-embedding-gate-capacity-cpu-budget.py）。
    capacity_max = int(data.get("EMBEDDING_GATE_CAPACITY_MAX", data.get("EMBEDDING_GATE_CAPACITY", "1")))
    return reps, budget, True, capacity_max


def parse_worker_cpu(docs: list[dict]) -> tuple[int, float]:
    """(replicas, 每個 pod 的 containers limits.cpu 合計)；找不到時 (0, 0.0)。"""
    kind, name = PARSE_WORKER
    for d in docs:
        if d.get("kind") != kind or (d.get("metadata") or {}).get("name") != name or not in_chepb(d):
            continue
        r = (d.get("spec") or {}).get("replicas")
        pod_spec = pod_template_spec(d) or {}
        per = sum(
            parse_cpu((((c.get("resources") or {}).get("limits")) or {}).get("cpu"))
            for c in pod_spec.get("containers") or []
        )
        return (1 if r is None else int(r)), per
    return 0, 0.0


def cpu_bound_runnable(
    thread_budget: float, capacity_max: int, worker_reps: int, worker_cpu: float, cron_cpu: float = 0.0
) -> float:
    """同機 CPU 密集工作同時燒得到的核數：embedding 推論執行緒＋解析 worker 的 CFS 上限。

    各自合規（embedding 有自己的 limits 守門、worker 有自己的 limits）不代表加總放得下：
    2026-10-10 全節點約 40 條可運行執行緒對 14.8 核（PSI 0.96）；10/14～10/22 解析時段證據閘門
    P50 慢 20%。CPU 權重只分時間片，擋不住批次佔用同一顆實體核心，所以上限要用加總守。
    *worker_reps* 是有人在線時同時跑的副本數（`online_replicas`）：KEDA 只在沒人使用時多開。
    """
    return max(thread_budget - 1, 0) + capacity_max + worker_reps * worker_cpu + cron_cpu


def kustomize_build(repo: Path, overlay: Path) -> str:
    kustomize = os.environ.get("KUSTOMIZE", "kustomize")
    proc = subprocess.run(
        [kustomize, "build", "--enable-helm", str(overlay)],
        check=False, capture_output=True, text=True, cwd=str(repo),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"kustomize build {overlay} failed: {(proc.stderr or proc.stdout).strip()}"
        )
    return proc.stdout


def node_budget(profile: dict) -> tuple[float, int]:
    """What chepb may reserve on the node: allocatable − systemSlack − siblingSteady."""
    alloc, slack, siblings = profile["allocatable"], profile["systemSlack"], profile["siblingSteady"]
    alloc_cpu = os.environ.get("CHEPB_NODE_ALLOCATABLE_CPU", alloc["cpu"])
    alloc_mem = os.environ.get("CHEPB_NODE_ALLOCATABLE_MEM", alloc["memory"])
    cpu = parse_cpu(alloc_cpu) - parse_cpu(slack.get("cpu", 0)) - parse_cpu(siblings["cpu"])
    mem = parse_mem(alloc_mem) - parse_mem(slack["memory"]) - parse_mem(siblings["memory"])
    return cpu, mem


def evaluate(docs: list[dict], profile: dict) -> tuple[int, dict]:
    alloc_cpu = parse_cpu(profile["allocatable"]["cpu"])
    emb = profile["embedding"]
    cores_per_pass = parse_cpu(emb["coresPerForwardPass"])
    thread_budget_prof = parse_cpu(emb["threadBudget"])

    node_cpu, node_mem = node_budget(profile)
    derived = derive_quota(docs, NS, node_cpu=node_cpu, node_mem=node_mem)
    info(f"profile={PROFILE} allocatable.cpu={alloc_cpu}")
    for line in format_derivation(derived):
        info(line)

    rc = 0
    errors = check_split_quotas(
        docs, derived, services=QUOTA_NAME, batch=BATCH_QUOTA_NAME, batch_class=BATCH_CLASS
    )
    for e in errors:
        error(e)
    if errors:
        error(f"Run `{SCRIPT_NAME}.py --write` for derived-value drift (it updates {QUOTA}).")
        rc = 1
    else:
        info("OK: services / batch quotas match the derivation, services fit the node budget")
        lim_sum, lim_rows = steady_hpa_max(docs, limits=True)
        info(f"limits: informational HPA-max sum={fmt_gi(lim_sum)} (not quota-tracked)")
        for contrib, kind, name, reps, _per in lim_rows[:6]:
            info(f"  {fmt_gi(contrib):>8}  {kind}/{name}  reps={reps}")

    # Embedding cardinality from CPU budget (vertical scale raises alloc_cpu → may allow replicas>1)
    max_emb = int(alloc_cpu // cores_per_pass) if cores_per_pass > 0 else 0
    if max_emb < 1:
        max_emb = 1  # always allow 1; CFS will throttle — HA needs more CPU in profile
    emb_reps, emb_budget, emb_cm_resolved, emb_capacity_max = find_embedding(docs)
    if not emb_cm_resolved:
        error(
            "Deployment/chepb-embedding does not reference a rendered "
            "ConfigMap/chepb-embedding-runtime-config (hash suffix allowed); cannot check threadBudget drift."
        )
        rc = 1
    info(
        f"embedding: replicas={emb_reps} max_by_cpu={max_emb} "
        f"(floor({alloc_cpu}/{cores_per_pass})); threadBudget_cm={emb_budget} profile={thread_budget_prof}"
    )
    if emb_reps > max_emb:
        error(
            f"chepb-embedding replicas={emb_reps} > max_by_cpu={max_emb}. "
            f"Vertical-scale CPU in {PROFILE} or lower replicas."
        )
        rc = 1
    else:
        info("OK: embedding replicas fit allocatable CPU / coresPerForwardPass")

    if emb_budget is not None:
        b = parse_cpu(emb_budget)
        if abs(b - thread_budget_prof) > 1e-6:
            error(
                f"EMBEDDING_THREAD_BUDGET={emb_budget} ≠ profile.embedding.threadBudget={thread_budget_prof}. "
                f"Keep ConfigMap and {PROFILE} in sync when vertically scaling."
            )
            rc = 1
        elif b > alloc_cpu + 1e-6:
            error(f"EMBEDDING_THREAD_BUDGET={b} > allocatable.cpu={alloc_cpu}")
            rc = 1
        else:
            info("OK: EMBEDDING_THREAD_BUDGET matches profile and ≤ allocatable.cpu")

        manifest_reps, w_cpu = parse_worker_cpu(docs)
        w_reps = online_replicas(docs, PARSE_WORKER[1], manifest_reps)
        if w_reps and w_cpu <= 0:
            error(f"{PARSE_WORKER[0]}/{PARSE_WORKER[1]} has no limits.cpu — its CPU cannot be bounded against embedding")
            rc = 1
        cron_rows = unsuspended_heavy_cron_cpu(docs, namespace=NS)
        cron_cpu = sum(cpu_v for _, cpu_v in cron_rows)
        runnable = cpu_bound_runnable(b, emb_capacity_max, w_reps, w_cpu, cron_cpu)
        cron_desc = ", ".join(f"{name} {cpu_v:g}" for name, cpu_v in cron_rows) or "none"
        info(
            f"cpu-bound: embedding ({b:g} − 1) + {emb_capacity_max} + parse-worker {w_reps} × {w_cpu:g} "
            f"+ heavy-crons {cron_cpu:g} ({cron_desc}) = {runnable:g} vs allocatable.cpu={alloc_cpu}"
        )
        if runnable > alloc_cpu + 1e-6:
            error(
                f"embedding inference threads + parse-worker CPU limits + heavy crons = {runnable:g} > "
                f"allocatable.cpu={alloc_cpu} — parsing would contend with online rerank/embedding; "
                "lower worker replicas × limits.cpu (limits.cpu ≥ 2: the page pool deadlocks at size 1), "
                "EMBEDDING_THREAD_BUDGET, or keep the heavy CronJob suspended"
            )
            rc = 1
        else:
            info("OK: embedding inference threads + parse worker CPU fit allocatable.cpu")

    return rc, derived


def write_derived(repo_root: Path, derived: dict) -> None:
    """Apply the derived hards to the prod ResourceQuota manifest."""
    set_quota_hard(
        repo_root / QUOTA,
        {
            QUOTA_NAME: {
                "requests.memory": f'"{derived["hard_mem_gi"]}Gi"',
                "requests.cpu": f'"{derived["hard_cpu"]}"',
            },
            BATCH_QUOTA_NAME: {
                "requests.memory": f'"{derived["batch_mem_gi"]}Gi"',
                "requests.cpu": f'"{derived["batch_cpu"]}"',
            },
        },
    )
    info(f"wrote derived hard into {QUOTA}")


_SELFTEST_DOCS = """
apiVersion: scheduling.k8s.io/v1
kind: PriorityClass
metadata:
  name: chepb-prod-batch
value: -10
preemptionPolicy: Never
---
apiVersion: v1
kind: ResourceQuota
metadata:
  name: chepb-quota
  namespace: chepb
spec:
  hard:
    requests.memory: "9Gi"
    requests.cpu: "7"
  scopeSelector:
    matchExpressions:
      - {scopeName: PriorityClass, operator: NotIn, values: ["chepb-prod-batch"]}
---
apiVersion: v1
kind: ResourceQuota
metadata:
  name: chepb-batch-quota
  namespace: chepb
spec:
  hard:
    requests.memory: "2Gi"
    requests.cpu: "3"
  scopeSelector:
    matchExpressions:
      - {scopeName: PriorityClass, operator: In, values: ["chepb-prod-batch"]}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: big
  namespace: chepb
spec:
  replicas: 1
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1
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
  namespace: chepb
spec:
  instances: 1
  resources:
    requests: {memory: 1Gi, cpu: "1"}
---
apiVersion: batch/v1
kind: CronJob
metadata:
  name: nightly
  namespace: chepb
spec:
  schedule: "0 3 * * *"
  jobTemplate:
    spec:
      template:
        spec:
          priorityClassName: chepb-prod-batch
          containers:
            - name: c
              resources:
                requests: {memory: 2Gi, cpu: "1"}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: elsewhere
  namespace: langfuse-prod
spec:
  replicas: 4
  template:
    spec:
      containers:
        - name: c
          resources:
            requests: {memory: 8Gi, cpu: "8"}
"""

# 16 CPU / 16Gi node, 1Gi slack, 2 CPU / 3Gi of sibling namespaces → budget 14 CPU / 12Gi.
_SELFTEST_PROFILE = {
    "allocatable": {"cpu": "16", "memory": "16Gi"},
    "systemSlack": {"memory": "1Gi"},
    "siblingSteady": {"cpu": "2", "memory": "3Gi"},
}


def selftest() -> int:
    docs = load_docs(_SELFTEST_DOCS)
    cpu, mem = node_budget(_SELFTEST_PROFILE)
    d = derive_quota(docs, NS, node_cpu=cpu, node_mem=mem)
    # services = big 4Gi/3 + CNPG 1Gi/1 + big's surge 4Gi/3 → 9Gi / 7 CPU (the
    # langfuse-prod Deployment is another namespace and must not count);
    # batch = the 2Gi / 1 CPU CronJob.
    if (d["hard_mem_gi"], d["hard_cpu"], d["batch_mem_gi"], d["batch_cpu"]) != (9, 7, 2, 1):
        error(f"selftest: derived {d['hard_mem_gi']}Gi/{d['hard_cpu']} + {d['batch_mem_gi']}Gi/{d['batch_cpu']}")
        return 1
    split = dict(services=QUOTA_NAME, batch=BATCH_QUOTA_NAME, batch_class=BATCH_CLASS)
    drifted = load_docs(_SELFTEST_DOCS.replace('requests.cpu: "3"\n  scopeSelector', 'requests.cpu: "1"\n  scopeSelector'))
    if check_split_quotas(drifted, d, **split) != []:
        error(f"selftest: matching quotas must pass, got {check_split_quotas(drifted, d, **split)}")
        return 1
    if not check_split_quotas(docs, d, **split):
        error("selftest: a batch hard that disagrees with the derivation must fail")
        return 1
    unscoped = load_docs(drifted_text := _SELFTEST_DOCS.replace('operator: NotIn', 'operator: In'))
    if not check_split_quotas(unscoped, d, **split) or not drifted_text:
        error("selftest: a services quota scoped to the batch class must fail")
        return 1
    stray = load_docs(_SELFTEST_DOCS.replace("priorityClassName: chepb-prod-batch", "priorityClassName: chepb-prod"))
    if not any("CronJob/nightly" in e for e in check_split_quotas(stray, d, **split)):
        error("selftest: a CronJob outside the batch class must fail")
        return 1
    tight = derive_quota(docs, NS, node_cpu=cpu, node_mem=parse_mem("8Gi"))
    if not any("node budget" in e for e in check_split_quotas(drifted, tight, **split)):
        error("selftest: a 9Gi services hard on an 8Gi node budget must fail")
        return 1
    if derive_quota([x for x in docs if x.get("kind") != "Cluster"], NS, node_cpu=cpu, node_mem=mem)["hard_cpu"] != 6:
        error("selftest: dropping the CNPG Cluster must lower the derived CPU hard")
        return 1
    positive = load_docs(_SELFTEST_DOCS.replace("value: -10", "value: 10"))
    if not any("PriorityClass/" in e for e in check_split_quotas(positive, d, **split)):
        error("selftest: a batch class that is not below unclassed pods must fail")
        return 1
    never = load_docs(_SELFTEST_DOCS.replace("          priorityClassName: chepb-prod-batch", "          priorityClassName: chepb-prod-batch\n          restartPolicy: Never"))
    if not any("podFailurePolicy" in e for e in check_split_quotas(never, d, **split)):
        error("selftest: a Never CronJob without the DisruptionTarget Ignore rule must fail")
        return 1
    # 加總：(9 − 1) + 3 + 1 × 3 = 14 ≤ 14.8；三個 replica 時 20 必須擋下。
    if cpu_bound_runnable(9, 3, 1, 3.0) != 14 or cpu_bound_runnable(9, 3, 3, 3.0) <= 14.8:
        error("selftest: embedding + parse worker CPU sum mis-derived")
        return 1
    if cpu_bound_runnable(9, 3, 1, 3.0, 3.0) <= 14.8:
        error("selftest: an unsuspended 3-core cron must push prod over allocatable")
        return 1
    worker = load_docs(
        "kind: Deployment\nmetadata: {name: chepb-parse-worker, namespace: chepb}\nspec:\n  replicas: 2\n"
        "  template:\n    spec:\n      containers:\n        - {name: worker, resources: {limits: {cpu: '3'}}}\n"
        "      initContainers:\n        - {name: w, resources: {limits: {cpu: '1'}}}\n"
    )
    if parse_worker_cpu(worker) != (2, 3.0) or parse_worker_cpu(docs) != (0, 0.0):
        error(f"selftest: parse_worker_cpu read {parse_worker_cpu(worker)} (init containers must not count)")
        return 1
    # 線上閘門：公式在有人使用時把副本釘在 1，加總只算 1 個；拿掉閘門就照上限 3 算。
    gated = load_docs(
        "kind: ScaledObject\nmetadata: {name: parse-worker}\nspec:\n  scaleTargetRef: {name: chepb-parse-worker}\n"
        "  minReplicaCount: 1\n  maxReplicaCount: 3\n"
        "  advanced: {scalingModifiers: {formula: 'online > 0 ? 1 : backlog'}}\n"
        "  triggers: [{type: prometheus, name: backlog}, {type: prometheus, name: online}]\n"
    )
    ungated = load_docs(
        "kind: ScaledObject\nmetadata: {name: parse-worker}\nspec:\n  scaleTargetRef: {name: chepb-parse-worker}\n"
        "  minReplicaCount: 1\n  maxReplicaCount: 3\n  triggers: [{type: prometheus, name: backlog}]\n"
    )
    if online_replicas(gated, "chepb-parse-worker", 1) != 1 or online_replicas(ungated, "chepb-parse-worker", 1) != 3:
        error("selftest: online_replicas must honour only the online gate (otherwise maxReplicaCount)")
        return 1
    if online_replicas(docs, "chepb-parse-worker", 2) != 2:
        error("selftest: without a ScaledObject online_replicas must be the manifest replicas")
        return 1
    info("selftest OK")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo-root", type=Path, default=Path("."))
    p.add_argument("--write", action="store_true", help="apply the derived hard values")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args(argv)
    if args.selftest:
        return selftest()
    repo = args.repo_root.resolve()
    try:
        profile = load_profile(repo)
        info(f"rendering {OVERLAY} + {INFRA_OVERLAY} …")
        text = (
            kustomize_build(repo, repo / OVERLAY)
            + "\n---\n"
            + kustomize_build(repo, repo / INFRA_OVERLAY)
        )
        rc, derived = evaluate(load_docs(text), profile)
        if rc and args.write:
            write_derived(repo, derived)
            return 0
        return rc
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
