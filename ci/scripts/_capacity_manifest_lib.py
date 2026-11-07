#!/usr/bin/env python3
"""
_capacity_manifest_lib.py

Shared capacity-calculation / memory-unit-parsing / pod-template helpers for
the K8s capacity & quota CI scripts:
check-staging-quota-headroom.py, check-prod-quota-headroom.py,
check-ci-resource-groups.py, check-embedding-gate-capacity-cpu-budget.py.

Import-only module -- no CLI entrypoint besides --selftest.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

import yaml


def parse_mem(value: object) -> int:
    """Convert Kubernetes memory quantity string/int (e.g. '512Mi', '4Gi', '500M') to bytes."""
    if value is None:
        return 0
    s = str(value).strip()
    m = re.fullmatch(r"(?i)(\d+(?:\.\d+)?)(Ei|Pi|Ti|Gi|Mi|Ki|E|P|T|G|M|K)?", s)
    if not m:
        raise ValueError(f"unparseable memory quantity: {value!r}")
    n = float(m.group(1))
    u = (m.group(2) or "").lower()
    mult = {
        "ki": 1024,
        "mi": 1024**2,
        "gi": 1024**3,
        "ti": 1024**4,
        "pi": 1024**5,
        "ei": 1024**6,
        "k": 1000,
        "m": 1000**2,
        "g": 1000**3,
        "t": 1000**4,
        "p": 1000**5,
        "e": 1000**6,
        "": 1,
    }
    return int(n * mult[u])


def parse_cpu(value: object) -> float:
    """Return CPU cores as float (supports 'm' millicores and cores)."""
    if value is None:
        return 0.0
    s = str(value).strip().lower()
    if s.endswith("m"):
        return float(s[:-1]) / 1000.0
    return float(s)


def fmt_gi(num_bytes: int) -> str:
    """Format bytes as Gi string (e.g. 6.00Gi)."""
    return f"{num_bytes / 1024**3:.2f}Gi"


def load_docs(text: str) -> list[dict]:
    """Load all valid YAML dictionary documents from text."""
    return [d for d in yaml.safe_load_all(text) if isinstance(d, dict)]


def pod_template_spec(doc: dict) -> dict | None:
    """Extract pod spec from Deployment, StatefulSet, Job, or CronJob document."""
    kind = doc.get("kind")
    spec = doc.get("spec") or {}
    if kind in ("Deployment", "StatefulSet", "DaemonSet", "Job"):
        return ((spec.get("template") or {}).get("spec")) or None
    if kind == "CronJob":
        job_spec = (spec.get("jobTemplate") or {}).get("spec") or {}
        return ((job_spec.get("template") or {}).get("spec")) or None
    return None


_KUSTOMIZE_HASH_SUFFIX = re.compile(r"-[a-z0-9]{10}$")

# infrastructure/base/namespace/limitrange.yaml — what the LimitRanger
# admission plugin injects into a container that declares no requests of its own.
LIMITRANGE_DEFAULT_CPU = 0.05
LIMITRANGE_DEFAULT_MEM = 64 * 1024**2


def referenced_configmap_data(docs: list[dict], pod_spec: dict, base_name: str) -> dict | None:
    """Return data of the ConfigMap `base_name` that `pod_spec` actually references.

    configMapGenerator appends a content hash (`<base_name>-<10 chars>`) and kustomize
    rewrites the references, so the rendered name is only knowable from the pod spec.
    Returns None when the pod spec references no such ConfigMap or it is absent from
    the rendered docs — callers must fail on None rather than fall back to defaults.
    """
    names: set[str] = set()
    for key in ("containers", "initContainers"):
        for c in pod_spec.get(key) or []:
            for e in c.get("env") or []:
                ref = (e.get("valueFrom") or {}).get("configMapKeyRef") or {}
                if ref.get("name"):
                    names.add(ref["name"])
            for ef in c.get("envFrom") or []:
                ref = ef.get("configMapRef") or {}
                if ref.get("name"):
                    names.add(ref["name"])
    for v in pod_spec.get("volumes") or []:
        ref = v.get("configMap") or {}
        if ref.get("name"):
            names.add(ref["name"])
    matched = {n for n in names if n == base_name or _KUSTOMIZE_HASH_SUFFIX.sub("", n) == base_name}
    if len(matched) != 1:
        return None
    (name,) = matched
    for d in docs:
        if d.get("kind") == "ConfigMap" and (d.get("metadata") or {}).get("name") == name:
            return d.get("data") or {}
    return None


# ── Effective pod requests (the quantity ResourceQuota actually charges) ──────
#
# k8s charges a pod max(sum(regular containers), max(initContainers)) per resource
# — init containers run before the regular ones, so their requests overlap rather
# than add. Summing both (what the older helpers below do) over-counts any pod with
# a sizeable init container: CNPG charges 2Gi for chepb-postgres, whose bootstrap
# init container declares the same 2Gi, and a naive sum reports 4Gi.
# Sidecars (initContainers with restartPolicy: Always) stay up for the pod's whole
# life, so they count into the regular sum instead.
#
# Reference: https://kubernetes.io/docs/concepts/workloads/pods/init-containers/#resource-sharing-within-containers


def pod_effective_requests(pod_spec: dict) -> tuple[float, int]:
    """Return (cpu cores, memory bytes) a ResourceQuota charges for one such pod."""
    run_cpu = 0.0
    run_mem = 0
    init_cpu = 0.0
    init_mem = 0
    for c in pod_spec.get("containers") or []:
        reqs = ((c.get("resources") or {}).get("requests")) or {}
        run_cpu += parse_cpu(reqs.get("cpu"))
        run_mem += parse_mem(reqs.get("memory"))
    for c in pod_spec.get("initContainers") or []:
        reqs = ((c.get("resources") or {}).get("requests")) or {}
        cpu_v, mem_v = parse_cpu(reqs.get("cpu")), parse_mem(reqs.get("memory"))
        if c.get("restartPolicy") == "Always":  # sidecar: concurrent with the app
            run_cpu += cpu_v
            run_mem += mem_v
        else:
            init_cpu = max(init_cpu, cpu_v)
            init_mem = max(init_mem, mem_v)
    return max(run_cpu, init_cpu), max(run_mem, init_mem)


def hpa_max_replicas(docs: list[dict]) -> dict[tuple[str, str], int]:
    """(kind, name) → autoscaler 上限副本數，涵蓋 HPA 與 KEDA ScaledObject。

    配額必須容得下擴到上限的最壞情況；漏掉 ScaledObject 會讓配額縮回 min 副本的量，擴容時被 quota 擋下。
    ScaledObject 的 scaleTargetRef.kind 預設 Deployment，上限欄位是 maxReplicaCount（預設 100）。
    """
    out: dict[tuple[str, str], int] = {}
    for d in docs:
        kind_of_scaler = d.get("kind")
        if kind_of_scaler not in ("HorizontalPodAutoscaler", "ScaledObject"):
            continue
        spec = d.get("spec") or {}
        ref = spec.get("scaleTargetRef") or {}
        kind = ref.get("kind") or ("Deployment" if kind_of_scaler == "ScaledObject" else None)
        name = ref.get("name")
        if not kind or not name:
            continue
        if kind_of_scaler == "ScaledObject":
            reps = spec.get("maxReplicaCount", spec.get("minReplicaCount"))
        else:
            reps = spec.get("maxReplicas", spec.get("minReplicas"))
        if reps is not None:
            out[(kind, name)] = int(reps)
    return out


# 一般與超大檔共用同一批解析槽。式子見 apps/base/parse-worker/oversize/scaledobject.yaml。
# 配額記這個式子的聯合尖峰，不把兩個 maxReplicaCount 相加：有小檔時是一般通道上限 + 1，
# 只剩大檔時是一般通道的 min + 超大檔上限，兩邊的 pod 規格相同，尖峰 pod 數取較大的那側。
_OVERSIZE_SHARED_BUDGET = "online > 0 ? 0 : (small > 0 ? (large > 0 ? 1 : 0) : large)"
_ONLINE_GATE = re.compile(r"online > 0 \? (\d+) : .+")


def _scaling_formula(spec: dict) -> str:
    raw = str(((spec.get("advanced") or {}).get("scalingModifiers") or {}).get("formula") or "")
    return " ".join(raw.split())


def docling_joint_replicas(docs: list[dict]) -> dict[str, int] | None:
    """一般與超大檔 Deployment 在配額裡各要記幾個副本。式子對不上時回 None，呼叫端照 maxReplicaCount。"""
    by_target: dict[str, dict] = {}
    for doc in docs:
        if doc.get("kind") != "ScaledObject":
            continue
        spec = doc.get("spec") or {}
        target = (spec.get("scaleTargetRef") or {}).get("name")
        if target in ("chepb-parse-worker", "chepb-parse-worker-oversize"):
            by_target[target] = spec
    if set(by_target) != {"chepb-parse-worker", "chepb-parse-worker-oversize"}:
        return None
    general = by_target["chepb-parse-worker"]
    oversize = by_target["chepb-parse-worker-oversize"]
    gate = _ONLINE_GATE.fullmatch(_scaling_formula(general))
    if gate is None or _scaling_formula(oversize) != _OVERSIZE_SHARED_BUDGET:
        return None
    general_min = int(general.get("minReplicaCount", 0))
    general_max = int(general.get("maxReplicaCount", general_min))
    oversize_min = int(oversize.get("minReplicaCount", 0))
    oversize_max = int(oversize.get("maxReplicaCount", oversize_min))

    def clamp(count: int, lower: int, upper: int) -> int:
        return max(lower, min(upper, count))

    online_general = int(gate.group(1))
    cases = (
        (clamp(online_general, general_min, general_max), clamp(0, oversize_min, oversize_max)),
        (general_max, clamp(1, oversize_min, oversize_max)),
        (general_max, clamp(0, oversize_min, oversize_max)),
        (clamp(0, general_min, general_max), oversize_max),
        (clamp(0, general_min, general_max), clamp(0, oversize_min, oversize_max)),
    )
    general_replicas, oversize_replicas = max(cases, key=lambda pair: pair[0] + pair[1])
    return {
        "chepb-parse-worker": general_replicas,
        "chepb-parse-worker-oversize": oversize_replicas,
    }


def steady_workloads(docs: list[dict]) -> list[tuple[str, int, float, int]]:
    """Every long-running pod producer as (kind/name, replicas, cpu, mem bytes).

    Enumerates by "does this object own long-running pods", not by an allowlist of
    two kinds: CNPG Cluster/Pooler pods occupy the same ResourceQuota as Deployments
    do, and leaving them out is what let staging's hard drift ~2 CPU / 2Gi under its
    real steady floor until a rolling update deadlocked on `exceeded quota`.
    Replicas are taken at HPA maxReplicas, the worst case the quota must admit.
    The two Docling parse deployments share one slot budget (docling_joint_replicas);
    their maxReplicaCount values are not summed.
    """
    hpa = hpa_max_replicas(docs)
    joint = docling_joint_replicas(docs)
    rows: list[tuple[str, int, float, int]] = []
    for d in docs:
        kind = d.get("kind")
        name = (d.get("metadata") or {}).get("name") or ""
        spec = d.get("spec") or {}
        if kind in ("Deployment", "StatefulSet", "DaemonSet"):
            replicas = 1 if kind == "DaemonSet" else int(spec.get("replicas") or 1)
            replicas = max(replicas, hpa.get((kind, name), replicas))
            if joint and name in joint:
                replicas = joint[name]
            cpu_v, mem_v = pod_effective_requests(pod_template_spec(d) or {})
        elif kind == "Cluster" and str(d.get("apiVersion", "")).startswith("postgresql.cnpg.io/"):
            replicas = int(spec.get("instances") or 1)
            reqs = (spec.get("resources") or {}).get("requests") or {}
            # CNPG mirrors these onto both the postgres container and its bootstrap
            # init container, so the effective charge is the declared value itself.
            cpu_v, mem_v = parse_cpu(reqs.get("cpu")), parse_mem(reqs.get("memory"))
        elif kind == "Pooler" and str(d.get("apiVersion", "")).startswith("postgresql.cnpg.io/"):
            replicas = int(spec.get("instances") or 1)
            cpu_v, mem_v = pod_effective_requests(
                ((spec.get("template") or {}).get("spec")) or {}
            )
            # A Pooler template with no resources gets the namespace LimitRange
            # defaults; CNPG's own pgbouncer defaults are smaller, so the floor wins.
            cpu_v = max(cpu_v, LIMITRANGE_DEFAULT_CPU)
            mem_v = max(mem_v, LIMITRANGE_DEFAULT_MEM)
        else:
            continue
        if cpu_v or mem_v:
            rows.append((f"{kind}/{name}", replicas, cpu_v, mem_v))
    rows.sort(key=lambda r: r[3] * r[1], reverse=True)
    return rows


def rollout_surge(docs: list[dict]) -> list[tuple[str, int, float, int]]:
    """Extra pods a rolling update may add, as (kind/name, surge pods, cpu, mem).

    This is the term the quota MUST keep free: a surge pod that quota rejects leaves
    the Deployment at ProgressDeadlineExceeded forever (Argo reports Degraded and the
    old ReplicaSet keeps serving), whereas a rejected Job pod is retried by its
    controller. StatefulSet rolling updates never surge.
    """
    hpa = hpa_max_replicas(docs)
    rows: list[tuple[str, int, float, int]] = []
    for d in docs:
        if d.get("kind") != "Deployment":
            continue
        spec = d.get("spec") or {}
        name = (d.get("metadata") or {}).get("name") or ""
        strategy = spec.get("strategy") or {}
        if strategy.get("type") == "Recreate":
            continue
        replicas = int(spec.get("replicas") or 1)
        replicas = max(replicas, hpa.get(("Deployment", name), replicas))
        raw = (strategy.get("rollingUpdate") or {}).get("maxSurge", "25%")
        if isinstance(raw, str) and raw.endswith("%"):
            surge = -(-replicas * int(raw[:-1]) // 100)  # k8s rounds maxSurge up
        else:
            surge = int(raw)
        if surge <= 0:
            continue
        cpu_v, mem_v = pod_effective_requests(pod_template_spec(d) or {})
        if cpu_v or mem_v:
            rows.append((f"Deployment/{name}", surge, surge * cpu_v, surge * mem_v))
    rows.sort(key=lambda r: r[3], reverse=True)
    return rows


def _cron_field(expr: str, lo: int, hi: int) -> set[int]:
    """Expand one cron field (`*`, `a-b`, `a,b`, `*/n`, `a-b/n`) to its value set."""
    out: set[int] = set()
    for part in expr.split(","):
        step = 1
        if "/" in part:
            part, raw_step = part.split("/", 1)
            step = int(raw_step)
        if part == "*":
            start, end = lo, hi
        elif "-" in part.lstrip("-"):
            start, end = (int(x) for x in part.split("-", 1))
        else:
            start = end = int(part)
            if step > 1:  # `n/step` means "from n, every step" — same as `n-hi/step`
                end = hi
        out.update(range(start, end + 1, step))
    return out


def embedding_runtime(docs: list[dict], namespace: str) -> tuple[int, str | None, bool, int]:
    """(replicas, thread budget, configmap resolved, gate capacity max) for chepb-embedding."""
    reps = 0
    pod_spec = None
    for d in docs:
        if d.get("kind") != "Deployment" or (d.get("metadata") or {}).get("name") != "chepb-embedding":
            continue
        ns = ((d.get("metadata") or {}).get("namespace")) or ""
        if ns not in ("", namespace):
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
    capacity_max = int(data.get("EMBEDDING_GATE_CAPACITY_MAX", data.get("EMBEDDING_GATE_CAPACITY", "1")))
    return reps, budget, True, capacity_max


def deployment_cpu_limit(docs: list[dict], namespace: str, name: str) -> tuple[int, float]:
    """(replicas, containers limits.cpu 合計)。找不到時 (0, 0.0)。"""
    for d in docs:
        if d.get("kind") != "Deployment" or (d.get("metadata") or {}).get("name") != name:
            continue
        ns = ((d.get("metadata") or {}).get("namespace")) or ""
        if ns not in ("", namespace):
            continue
        r = (d.get("spec") or {}).get("replicas")
        pod = pod_template_spec(d) or {}
        per = sum(
            parse_cpu((((c.get("resources") or {}).get("limits")) or {}).get("cpu"))
            for c in pod.get("containers") or []
        )
        return (1 if r is None else int(r)), per
    return 0, 0.0


def online_replicas(docs: list[dict], name: str, manifest_replicas: int) -> int:
    """有人在線上使用時，這個 Deployment 同時跑的副本數——CPU 加總守門用的就是這個數。

    沒有 ScaledObject：manifest 的 replicas。ScaledObject 以 ``online > 0 ? N : …`` 把線上負載期間
    釘在 N（KEDA 的 scalingModifiers.formula，見 apps/base/parse-worker/general/scaledobject.yaml）：用 N。
    其餘 ScaledObject 一律取 maxReplicaCount（最壞情況）——公式拿掉線上閘門，加總就會照上限算而擋下。
    """
    for d in docs:
        spec = d.get("spec") or {}
        if d.get("kind") != "ScaledObject" or (spec.get("scaleTargetRef") or {}).get("name") != name:
            continue
        formula = str(((spec.get("advanced") or {}).get("scalingModifiers") or {}).get("formula") or "")
        gated = re.fullmatch(r"\s*online\s*>\s*0\s*\?\s*(\d+)\s*:.+", formula)
        triggers = {t.get("name") for t in spec.get("triggers") or []}
        if gated and "online" in triggers:
            return int(gated.group(1))
        return int(spec.get("maxReplicaCount", spec.get("minReplicaCount", manifest_replicas)))
    return manifest_replicas


# 知識庫解析 worker 依通道各一個 Deployment（apps/base/parse-worker/{general,oversize,vision}）。
PARSE_WORKERS = ("chepb-parse-worker", "chepb-parse-worker-oversize", "chepb-parse-worker-vision")


def parse_workers_online_cpu(
    docs: list[dict], namespace: str, names: tuple[str, ...]
) -> tuple[float, str]:
    """有人在線時各解析 worker（每個通道一個 Deployment）同時燒得到的核數合計，與逐項說明。

    每個 Deployment 取 `online_replicas` × limits.cpu；任何一個沒有 limits.cpu 都會讓合計失去上界，
    呼叫端要先檢查（回傳的說明裡該項是 0 × 0）。
    """
    total = 0.0
    parts: list[str] = []
    for name in names:
        manifest_reps, cpu_v = deployment_cpu_limit(docs, namespace, name)
        reps = online_replicas(docs, name, manifest_reps)
        total += reps * cpu_v
        parts.append(f"{name.removeprefix('chepb-')} {reps} × {cpu_v:g}")
    return total, " + ".join(parts)


def cpu_bound_total(
    thread_budget: float, capacity_max: int, worker_reps: int, worker_cpu: float, cron_cpu: float = 0.0
) -> float:
    """embedding 推論執行緒 + 解析上限 + 會排程的重 CPU CronJob 上限。"""
    return max(thread_budget - 1, 0) + capacity_max + worker_reps * worker_cpu + cron_cpu


def unsuspended_heavy_cron_cpu(docs: list[dict], *, namespace: str, floor: float = 2.0) -> list[tuple[str, float]]:
    """會排程、且 CPU 上限至少 *floor* 核的 CronJob：(name, limits.cpu)。

    頁面池在 1 核會死鎖，所以這類工作的上限就是它會燒的量。暫停的不計：它不會被放行。
    """
    rows: list[tuple[str, float]] = []
    for d in docs:
        if d.get("kind") != "CronJob":
            continue
        ns = ((d.get("metadata") or {}).get("namespace")) or ""
        if ns not in ("", namespace):
            continue
        spec = d.get("spec") or {}
        if spec.get("suspend") is True:
            continue
        pod = pod_template_spec(d) or {}
        cpu_v = sum(
            parse_cpu((((c.get("resources") or {}).get("limits")) or {}).get("cpu"))
            for c in pod.get("containers") or []
        )
        if cpu_v + 1e-9 < floor:
            continue
        rows.append(((d.get("metadata") or {}).get("name") or "", cpu_v))
    return rows


def cron_start_peak(docs: list[dict]) -> tuple[float, int, str, list[str]]:
    """Worst-case (cpu, mem, "HH:MM", names) of CronJobs able to fire together.

    Sweeps the 1440 minute-of-day slots and sums every CronJob whose minute and hour
    fields admit that slot, ignoring day-of-month/month/day-of-week. That is a
    deliberate upper bound: a weekly and a 10-minute job that share 14:00 are counted
    together even though they only collide on that weekday. Being an upper bound is
    the point — the quota should not be sized by which day it is.
    """
    jobs: list[tuple[set[int], set[int], float, int, str]] = []
    for d in docs:
        if d.get("kind") != "CronJob":
            continue
        spec = d.get("spec") or {}
        if spec.get("suspend") is True:
            continue  # 不會啟動，不占批次配額尖峰
        fields = str(spec.get("schedule") or "").split()
        if len(fields) != 5:
            continue  # @daily & friends: no minute granularity to reason about
        cpu_v, mem_v = pod_effective_requests(pod_template_spec(d) or {})
        if not (cpu_v or mem_v):
            continue
        jobs.append(
            (
                _cron_field(fields[0], 0, 59),
                _cron_field(fields[1], 0, 23),
                cpu_v,
                mem_v,
                (d.get("metadata") or {}).get("name") or "",
            )
        )
    best_mem = (0.0, 0, "--:--", [])
    best_cpu = 0.0
    for hour in range(24):
        for minute in range(60):
            hit = [j for j in jobs if minute in j[0] and hour in j[1]]
            mem_v = sum(j[3] for j in hit)
            cpu_v = sum(j[2] for j in hit)
            if cpu_v > best_cpu:
                best_cpu = cpu_v
            if mem_v > best_mem[1]:
                best_mem = (cpu_v, mem_v, f"{hour:02d}:{minute:02d}", sorted(j[4] for j in hit))
    # CPU 配額取所有分鐘的最大請求。只取記憶體尖峰那一分鐘會漏掉落在別的分鐘、請求較大的工作。
    return best_cpu, best_mem[1], best_mem[2], best_mem[3]


def container_memory_requests(pod_spec: dict) -> int:
    """Sum memory requests across containers and initContainers."""
    total = 0
    for key in ("containers", "initContainers"):
        for c in pod_spec.get(key) or []:
            reqs = ((c.get("resources") or {}).get("requests")) or {}
            total += parse_mem(reqs.get("memory"))
    return total


def container_memory_limits(pod_spec: dict) -> int:
    """Sum memory limits across containers and initContainers."""
    total = 0
    for key in ("containers", "initContainers"):
        for c in pod_spec.get(key) or []:
            lims = ((c.get("resources") or {}).get("limits")) or {}
            total += parse_mem(lims.get("memory"))
    return total


def container_cpu_requests(pod_spec: dict) -> float:
    """Sum CPU requests across containers and initContainers."""
    total = 0.0
    for key in ("containers", "initContainers"):
        for c in pod_spec.get(key) or []:
            reqs = ((c.get("resources") or {}).get("requests")) or {}
            total += parse_cpu(reqs.get("cpu"))
    return total


def container_cpu_limits(pod_spec: dict) -> float:
    """Sum CPU limits across containers and initContainers."""
    total = 0.0
    for key in ("containers", "initContainers"):
        for c in pod_spec.get(key) or []:
            lims = ((c.get("resources") or {}).get("limits")) or {}
            total += parse_cpu(lims.get("cpu"))
    return total


# ── Derived ResourceQuota hard (shared by the staging and prod gates) ─────────
#
# The namespace carries two scoped quotas, split by PriorityClass:
#
#   services  (PriorityClass NotIn [<batch class>])
#             hard = steady + largest rolling-update surge, and must fit the node budget
#   batch     (PriorityClass In [<batch class>])
#             hard = peak concurrent CronJob start
#
# Batch is not carved out of the node ledger on purpose: its class is the lowest on
# the node and never preempts, so it runs on whatever the scheduler has spare, waits
# (Pending / quota retry) when there is none, and is evicted first under pressure.
# Guaranteeing it ledger space would take that space from services — on staging the
# services hard alone fills the node budget.
#
# Why split: a surge pod the quota rejects deadlocks the Deployment at
# ProgressDeadlineExceeded (Argo Degraded, never self-heals), while a rejected Job
# pod is retried by its controller. With one shared quota, anything outside the
# render — ad-hoc golden-eval Jobs started with `--from=cronjob` — ate the surge
# headroom: 2026-09-29 four such Jobs (2Gi) left prod 4.8Gi free against
# chepb-embedding's 5Gi surge, and the rollout stuck for good. Scoping by class
# makes the rollout headroom structurally unreachable by batch work, whatever
# its count; batch simply queues against its own budget.
#
# Every term comes from the render or the capacity profile, so adding a workload
# moves the numbers by itself — the hand-filled constants these replace drifted
# from the workloads they described while every gate stayed green (see
# check-staging-quota-headroom.py's module docstring for the incident).


def in_namespace(doc: dict, namespace: str) -> bool:
    """True when the doc lands in `namespace` (cluster-scoped docs count as in)."""
    return (((doc.get("metadata") or {}).get("namespace")) or namespace) == namespace


def pod_priority_class(doc: dict) -> str:
    """priorityClassName of the pods a workload/CronJob/Job produces ("" if unset)."""
    return str((pod_template_spec(doc) or {}).get("priorityClassName") or "")


def batch_class_violations(docs: list[dict], batch_class: str) -> list[str]:
    """Pod producers on the wrong side of the batch/services split.

    CronJobs must carry `batch_class` (otherwise they, and every ad-hoc Job made from
    them with `--from=cronjob`, charge the services quota and can starve a rollout
    again). Everything else must not: long-running producers would compete with batch
    for its budget, and a declared Job is typically a sync hook — starved by a batch
    budget full of ad-hoc Jobs it would stall the Argo sync operation instead.
    """
    out: list[str] = []
    for d in docs:
        kind = d.get("kind")
        name = (d.get("metadata") or {}).get("name") or ""
        if kind == "CronJob":
            if pod_priority_class(d) != batch_class:
                out.append(f"{kind}/{name} priorityClassName={pod_priority_class(d)!r}, want {batch_class!r}")
        elif kind in ("Deployment", "StatefulSet", "DaemonSet", "Job"):
            if pod_priority_class(d) == batch_class:
                out.append(f"{kind}/{name} must not use the batch class {batch_class!r}")
        if kind == "CronJob" and (pod_template_spec(d) or {}).get("restartPolicy") == "Never":
            # The batch class is the lowest on the node, so preemption / pressure eviction
            # is expected; it must not count against backoffLimit (golden eval runs with 0).
            rules = (
                (((d.get("spec") or {}).get("jobTemplate") or {}).get("spec") or {}).get("podFailurePolicy") or {}
            ).get("rules") or []
            first = rules[0] if rules else {}
            if not (
                first.get("action") == "Ignore"
                and [(c.get("type"), str(c.get("status"))) for c in first.get("onPodConditions") or []]
                == [("DisruptionTarget", "True")]
            ):
                out.append(f"CronJob/{name} podFailurePolicy must start with Ignore on DisruptionTarget")
        if kind == "PriorityClass" and name == batch_class:
            if int(d.get("value", 0)) >= 0 or d.get("preemptionPolicy") != "Never":
                out.append(
                    f"PriorityClass/{name} must be below every unclassed pod (value < 0) and never preempt"
                )
    return out


def derive_quota(docs: list[dict], namespace: str, *, node_cpu: float, node_mem: int) -> dict:
    """Derive both scoped hards plus every term that went into them.

    `node_cpu`／`node_mem` are what this namespace may reserve on its node (from the
    capacity profile); the services hard must fit inside it.
    """
    scoped = [d for d in docs if in_namespace(d, namespace)]
    steady_rows = steady_workloads(scoped)
    steady_cpu = sum(r[1] * r[2] for r in steady_rows)
    steady_mem = sum(r[1] * r[3] for r in steady_rows)

    surge_rows = rollout_surge(scoped)
    surge_cpu = max((r[2] for r in surge_rows), default=0.0)
    surge_mem = max((r[3] for r in surge_rows), default=0)

    cron_cpu, cron_mem, cron_at, cron_names = cron_start_peak(scoped)

    # Rounded up to the units a human reads back in the manifest.
    hard_cpu = math.ceil(steady_cpu + surge_cpu)
    hard_mem_gi = math.ceil((steady_mem + surge_mem) / 1024**3)
    batch_cpu = math.ceil(cron_cpu)
    batch_mem_gi = math.ceil(cron_mem / 1024**3)
    return {
        "namespace": namespace,
        "steady_rows": steady_rows,
        "steady_cpu": steady_cpu,
        "steady_mem": steady_mem,
        "surge_rows": surge_rows,
        "surge_cpu": surge_cpu,
        "surge_mem": surge_mem,
        "cron": (cron_cpu, cron_mem, cron_at, cron_names),
        "node_cpu": node_cpu,
        "node_mem": node_mem,
        "hard_cpu": hard_cpu,
        "hard_mem_gi": hard_mem_gi,
        "batch_cpu": batch_cpu,
        "batch_mem_gi": batch_mem_gi,
        "services_fit_node": hard_cpu <= node_cpu and hard_mem_gi * 1024**3 <= node_mem,
    }


def format_derivation(derived: dict, *, top: int = 12) -> list[str]:
    """Human-readable lines explaining how the derived hards were reached."""
    out = [
        f"steady (HPA max, all pod producers in {derived['namespace']}): "
        f"cpu={derived['steady_cpu']:.2f}  mem={fmt_gi(derived['steady_mem'])}"
    ]
    for name, reps, cpu_v, mem_v in derived["steady_rows"][:top]:
        out.append(f"    {fmt_gi(reps * mem_v):>9}  cpu={reps * cpu_v:5.2f}  {name}  reps={reps}")
    if derived["surge_rows"]:
        name, pods, cpu_v, mem_v = derived["surge_rows"][0]
        out.append(f"rollout surge: {name} +{pods} pod(s) cpu={cpu_v:.2f} mem={fmt_gi(mem_v)}")
    out.append(
        f"services hard = steady + surge: requests.cpu={derived['hard_cpu']}  "
        f"requests.memory={derived['hard_mem_gi']}Gi"
    )
    cron_cpu, cron_mem, cron_at, cron_names = derived["cron"]
    out.append(
        f"node budget: cpu={derived['node_cpu']:.2f} mem={fmt_gi(derived['node_mem'])}; "
        f"CronJob peak at {cron_at}: cpu={cron_cpu:.2f} mem={fmt_gi(cron_mem)} ({len(cron_names)} jobs)"
    )
    out.append(
        f"batch hard = CronJob peak (opportunistic, outside the node ledger): requests.cpu={derived['batch_cpu']}  "
        f"requests.memory={derived['batch_mem_gi']}Gi"
    )
    return out


def set_quota_hard(path: Path, values: dict[str, dict[str, str]]) -> None:
    """Rewrite `hard` entries per ResourceQuota in a multi-document manifest.

    `values` maps quota name → {resource: rendered value}. Each quota document must
    exist and each resource line must match exactly once inside it — a silently
    skipped substitution would leave a stale hard while the gate reported success.
    """
    docs = path.read_text().split("\n---\n")
    for name, resources in values.items():
        hits = [i for i, doc in enumerate(docs) if re.search(rf"^\s*name:\s*{re.escape(name)}\s*$", doc, re.M)]
        if len(hits) != 1:
            raise RuntimeError(f"{path}: expected exactly 1 ResourceQuota named {name}, got {len(hits)}")
        doc = docs[hits[0]]
        for resource, value in resources.items():
            doc, count = re.subn(
                rf"^(\s*{re.escape(resource)}:\s*)\S+$", rf"\g<1>{value}", doc, count=1, flags=re.M
            )
            if count != 1:
                raise RuntimeError(f"{path}: {name} has no {resource} line")
        docs[hits[0]] = doc
    path.write_text("\n---\n".join(docs))


def quota_by_name(docs: list[dict], name: str) -> dict | None:
    for d in docs:
        if d.get("kind") == "ResourceQuota" and (d.get("metadata") or {}).get("name") == name:
            return d
    return None


def quota_scope(quota: dict) -> tuple[str, list[str]] | None:
    """(operator, values) of a PriorityClass scopeSelector, or None if unscoped."""
    for expr in ((quota.get("spec") or {}).get("scopeSelector") or {}).get("matchExpressions") or []:
        if expr.get("scopeName") == "PriorityClass":
            return str(expr.get("operator")), [str(v) for v in expr.get("values") or []]
    return None


def check_split_quotas(
    docs: list[dict], derived: dict, *, services: str, batch: str, batch_class: str
) -> list[str]:
    """Every way the rendered quotas can disagree with the derivation, as error lines."""
    errors: list[str] = []
    want = {
        services: (("NotIn", [batch_class]), derived["hard_cpu"], derived["hard_mem_gi"]),
        batch: (("In", [batch_class]), derived["batch_cpu"], derived["batch_mem_gi"]),
    }
    for name, (scope, cpu_v, mem_gi) in want.items():
        quota = quota_by_name(docs, name)
        if quota is None:
            errors.append(f"ResourceQuota/{name} not found in render")
            continue
        if quota_scope(quota) != scope:
            errors.append(f"ResourceQuota/{name} scope is {quota_scope(quota)}, want PriorityClass {scope}")
        hard = (quota.get("spec") or {}).get("hard") or {}
        for key in ("limits.memory", "limits.cpu"):
            if key in hard:
                errors.append(f"ResourceQuota/{name} must NOT set {key} (requests are the scheduling truth)")
        if parse_cpu(hard.get("requests.cpu")) != float(cpu_v):
            errors.append(f"ResourceQuota/{name} requests.cpu is {hard.get('requests.cpu')!r}, derived {cpu_v}")
        if parse_mem(hard.get("requests.memory")) != mem_gi * 1024**3:
            errors.append(
                f"ResourceQuota/{name} requests.memory is {hard.get('requests.memory')!r}, derived {mem_gi}Gi"
            )
    if not derived["services_fit_node"]:
        errors.append(
            f"services hard {derived['hard_cpu']} CPU / {derived['hard_mem_gi']}Gi exceeds the node budget "
            f"{derived['node_cpu']:.2f} CPU / {fmt_gi(derived['node_mem'])} — vertical-scale in the capacity "
            "profile or trim workload requests"
        )
    scoped = [d for d in docs if in_namespace(d, derived["namespace"])]
    errors.extend(batch_class_violations(scoped, batch_class))
    if not any(d.get("kind") == "PriorityClass" and (d.get("metadata") or {}).get("name") == batch_class for d in docs):
        errors.append(f"PriorityClass/{batch_class} not found in render")
    return errors


def apply_derived_values(path: Path, substitutions: list[tuple[str, str]]) -> None:
    """Rewrite `path` in place; every pattern must match exactly once.

    Deliberately strict: a silently-skipped substitution would leave a stale hard
    in the manifest while the gate reported that it had written the new one.
    """
    text = path.read_text()
    for pattern, repl in substitutions:
        text, count = re.subn(pattern, repl, text, count=1, flags=re.M)
        if count != 1:
            raise RuntimeError(f"{path}: expected exactly 1 match for {pattern!r}, got {count}")
    path.write_text(text)


def main() -> None:
    """Selftest for _capacity_manifest_lib."""
    assert parse_mem("512Mi") == 512 * 1024**2
    assert parse_mem("4Gi") == 4 * 1024**3
    assert parse_cpu("500m") == 0.5
    assert parse_cpu("2") == 2.0
    assert fmt_gi(4 * 1024**3) == "4.00Gi"
    spec = {"containers": [{"env": [{"valueFrom": {"configMapKeyRef": {"name": "rt-5bk74t6d5b"}}}]}]}
    docs = [{"kind": "ConfigMap", "metadata": {"name": "rt-5bk74t6d5b"}, "data": {"K": "8"}}]
    assert referenced_configmap_data(docs, spec, "rt") == {"K": "8"}
    assert referenced_configmap_data(docs, spec, "other") is None
    assert referenced_configmap_data([], spec, "rt") is None

    # effective requests: init overlaps the app, a sidecar adds to it
    init_pod = {
        "containers": [{"resources": {"requests": {"cpu": "2", "memory": "2Gi"}}}],
        "initContainers": [{"resources": {"requests": {"cpu": "2", "memory": "2Gi"}}}],
    }
    assert pod_effective_requests(init_pod) == (2.0, 2 * 1024**3)
    sidecar_pod = {
        "containers": [{"resources": {"requests": {"cpu": "1", "memory": "1Gi"}}}],
        "initContainers": [
            {"restartPolicy": "Always", "resources": {"requests": {"cpu": "1", "memory": "1Gi"}}}
        ],
    }
    assert pod_effective_requests(sidecar_pod) == (2.0, 2 * 1024**3)

    # CNPG Cluster pods occupy the quota just like Deployment pods do
    cnpg = {
        "apiVersion": "postgresql.cnpg.io/v1",
        "kind": "Cluster",
        "metadata": {"name": "pg"},
        "spec": {"instances": 2, "resources": {"requests": {"cpu": "2", "memory": "2Gi"}}},
    }
    assert ("Cluster/pg", 2, 2.0, 2 * 1024**3) in steady_workloads([cnpg])

    # 兩個解析 Deployment 的 max 都是 3，配額只記聯合尖峰 4（3+1），不記 6。
    shared = [
        {
            "kind": "ScaledObject",
            "metadata": {"name": "parse-worker"},
            "spec": {
                "scaleTargetRef": {"name": "chepb-parse-worker"},
                "minReplicaCount": 1,
                "maxReplicaCount": 3,
                "advanced": {"scalingModifiers": {"formula": "online > 0 ? 1 : backlog"}},
            },
        },
        {
            "kind": "ScaledObject",
            "metadata": {"name": "parse-worker-oversize"},
            "spec": {
                "scaleTargetRef": {"name": "chepb-parse-worker-oversize"},
                "minReplicaCount": 0,
                "maxReplicaCount": 3,
                "advanced": {
                    "scalingModifiers": {
                        "formula": "online > 0 ? 0 : (small > 0 ? (large > 0 ? 1 : 0) : large)"
                    }
                },
            },
        },
        {
            "kind": "Deployment",
            "metadata": {"name": "chepb-parse-worker"},
            "spec": {"template": {"spec": {"containers": [{"resources": {"requests": {"memory": "3Gi"}}}]}}},
        },
        {
            "kind": "Deployment",
            "metadata": {"name": "chepb-parse-worker-oversize"},
            "spec": {"template": {"spec": {"containers": [{"resources": {"requests": {"memory": "3Gi"}}}]}}},
        },
    ]
    charged = {name: reps for name, reps, _cpu, _mem in steady_workloads(shared)}
    assert charged["Deployment/chepb-parse-worker"] + charged["Deployment/chepb-parse-worker-oversize"] == 4
    assert docling_joint_replicas(shared[:1]) is None

    # maxSurge percentages round up; Recreate never surges
    surge_docs = [
        {
            "kind": "Deployment",
            "metadata": {"name": "d"},
            "spec": {
                "replicas": 3,
                "template": {"spec": {"containers": [{"resources": {"requests": {"cpu": "1"}}}]}},
            },
        }
    ]
    assert rollout_surge(surge_docs)[0][1] == 1  # ceil(3 × 25%)
    surge_docs[0]["spec"]["strategy"] = {"type": "Recreate"}
    assert rollout_surge(surge_docs) == []

    assert _cron_field("*/15", 0, 59) == {0, 15, 30, 45}
    assert _cron_field("1,3-5", 0, 59) == {1, 3, 4, 5}
    crons = [
        {
            "kind": "CronJob",
            "metadata": {"name": "weekly"},
            "spec": {
                "schedule": "0 14 * * 5",
                "jobTemplate": {
                    "spec": {
                        "template": {
                            "spec": {"containers": [{"resources": {"requests": {"memory": "1Gi"}}}]}
                        }
                    }
                },
            },
        },
        {
            "kind": "CronJob",
            "metadata": {"name": "every10"},
            "spec": {
                "schedule": "*/10 * * * *",
                "jobTemplate": {
                    "spec": {
                        "template": {
                            "spec": {"containers": [{"resources": {"requests": {"memory": "2Gi"}}}]}
                        }
                    }
                },
            },
        },
    ]
    cpu_peak, mem_peak, when, names = cron_start_peak(crons)
    assert (mem_peak, when, names) == (3 * 1024**3, "14:00", ["every10", "weekly"])
    paused = {
        "kind": "CronJob",
        "metadata": {"name": "paused"},
        "spec": {
            "suspend": True,
            "schedule": "0 14 * * *",
            "jobTemplate": {
                "spec": {
                    "template": {
                        "spec": {"containers": [{"resources": {"requests": {"memory": "9Gi", "cpu": "3"}}}]}
                    }
                }
            },
        },
    }
    assert cron_start_peak([*crons, paused])[1:] == (mem_peak, when, names)
    heavy = unsuspended_heavy_cron_cpu(
        [
            {
                "kind": "CronJob",
                "metadata": {"name": "geometry", "namespace": "chepb"},
                "spec": {
                    "suspend": False,
                    "jobTemplate": {"spec": {"template": {"spec": {"containers": [{"resources": {"limits": {"cpu": "3"}}}]} }}},
                },
            },
            {
                "kind": "CronJob",
                "metadata": {"name": "paused-heavy", "namespace": "chepb"},
                "spec": {
                    "suspend": True,
                    "jobTemplate": {"spec": {"template": {"spec": {"containers": [{"resources": {"limits": {"cpu": "3"}}}]} }}},
                },
            },
            {
                "kind": "CronJob",
                "metadata": {"name": "light", "namespace": "chepb"},
                "spec": {
                    "suspend": False,
                    "jobTemplate": {"spec": {"template": {"spec": {"containers": [{"resources": {"limits": {"cpu": "1"}}}]} }}},
                },
            },
        ],
        namespace="chepb",
    )
    assert heavy == [("geometry", 3.0)]

    print("[_capacity_manifest_lib] OK: all selftests passed")


if __name__ == "__main__":
    main()
