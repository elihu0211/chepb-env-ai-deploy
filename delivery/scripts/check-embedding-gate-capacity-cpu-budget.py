#!/usr/bin/env python3
"""
check-embedding-gate-capacity-cpu-budget.py

Guards the root cause of the 2026-08-05 staging-server CPU-overload incident from
recurring: the number of CPU threads chepb-embedding can want running at once
must never exceed the container's own declared resources.limits.cpu.

推論執行緒怎麼算（ONNX Runtime 1.26 原始碼，onnxruntime/core/common/threadpool.cc 與
include/onnxruntime/core/platform/EigenNonBlockingThreadPool.h）：大小 N 的 intra-op 池只建
N−1 條 worker，「the caller」算作第 N 條、一起執行平行區段；多個呼叫端同時 run() 時每條
呼叫執行緒各自參與（該標頭稱 multiple main threads）。兩個 ONNX session 共用一個全域池
（embedding/onnx_threads.py，大小＝EMBEDDING_THREAD_BUDGET），同時在 run() 的呼叫執行緒數
上限是閘門容量，所以同一時刻可運行的推論執行緒上限是

    (EMBEDDING_THREAD_BUDGET − 1) + capacity_max

它必須 ≤ limits.cpu × SAFETY_MARGIN。2026-09-28 以前這裡只驗 thread_budget 本身、少算
capacity_max − 1 條：當時兩區 (12 − 1) + 3 = 14 > 14 × 0.9 = 12.6 其實不合格，thread_budget
因此降為 10（(10 − 1) + 3 = 12 ≤ 12.6）；同日再把 limits.cpu 拉到 16、budget 回 12
（(12 − 1) + 3 = 14 ≤ 14.4）。

2026-08-05 事故（本檢查的由來）：EMBEDDING_GATE_CAPACITY 1→2 而 container 沒有
resources.limits.cpu，兩個併發 forward pass 想要 ~20 條不受限的執行緒，節點 CPU ~80%、
node_load1 爬過 22 不收斂，整台機器對 SSH/ping 無回應、強制重開機。記憶體全程正常。

container 沒宣告 resources.limits.cpu 時沒有上限可驗，該 overlay 略過（base 刻意不設，見
deployment.yaml）；staging／prod 兩個 overlay 都設了。capacity_max 取
EMBEDDING_GATE_CAPACITY_MAX，未設則取 EMBEDDING_GATE_CAPACITY（兩者都接進了 deployment
env，閘門建構時以前者夾住後者，見 embedding/settings.py）。

Usage:
  python3 infra/delivery/scripts/check-embedding-gate-capacity-cpu-budget.py
  python3 infra/delivery/scripts/check-embedding-gate-capacity-cpu-budget.py --selftest
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _paths import K8S  # noqa: E402

SCRIPT_NAME = "check-embedding-gate-capacity-cpu-budget"
DEPLOYMENT_NAME = "chepb-embedding"
CONTAINER_NAME = "embedding"
RUNTIME_CONFIGMAP_NAME = "chepb-embedding-runtime-config"
# 推論執行緒上限須落在 resources.limits.cpu 的這個比例內：CPU limit 是牆鐘時間上可見用量
# 的硬上限，不保證每條執行緒每一刻都做滿 1 核有效工作，留一點餘裕。
SAFETY_MARGIN = 0.9

OVERLAYS = (
    K8S / "apps/overlays/staging",
    K8S / "apps/overlays/prod",
)


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


sys.path.insert(0, str(Path(__file__).parent))
from _capacity_manifest_lib import (  # noqa: E402
    container_cpu_limits,
    load_docs,
    pod_template_spec,
    referenced_configmap_data,
)


def kustomize_build(repo_root: Path, overlay: Path) -> str:
    proc = subprocess.run(
        ["kustomize", "build", "--enable-helm", str(overlay)],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"kustomize build {overlay} failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
        )
    return proc.stdout


def find_deployment(docs: list[dict], name: str) -> dict | None:
    for d in docs:
        if d.get("kind") == "Deployment" and (d.get("metadata") or {}).get("name") == name:
            return d
    return None


def inference_threads(thread_budget: int, capacity_max: int) -> int:
    """同一時刻可運行的推論執行緒上限：池內 worker（budget − 1）＋每個併發 run() 的呼叫執行緒。"""
    return max(thread_budget - 1, 0) + capacity_max


def check_overlay(repo_root: Path, overlay: Path) -> int:
    info(f"rendering {overlay} …")
    docs = load_docs(kustomize_build(repo_root, overlay))

    deploy = find_deployment(docs, DEPLOYMENT_NAME)
    if deploy is None:
        error(f"{overlay}: Deployment/{DEPLOYMENT_NAME} not found in rendered output")
        return 1
    pod_spec = pod_template_spec(deploy)
    if pod_spec is None:
        error(f"{overlay}: could not extract pod spec from Deployment/{DEPLOYMENT_NAME}")
        return 1

    limit_cpu = container_cpu_limits(pod_spec)
    if limit_cpu <= 0:
        info(
            f"{overlay}: no resources.limits.cpu declared on container/{CONTAINER_NAME} — "
            "unbounded pod, nothing to validate the inference thread count against "
            "(any move to capacity>1 must add a limit first)"
        )
        return 0

    runtime_config = referenced_configmap_data(docs, pod_spec, RUNTIME_CONFIGMAP_NAME)
    if runtime_config is None:
        error(
            f"{overlay}: Deployment/{DEPLOYMENT_NAME} does not reference a rendered "
            f"ConfigMap/{RUNTIME_CONFIGMAP_NAME} (hash suffix allowed) — refusing to fall back "
            "to default thread budget"
        )
        return 1
    thread_budget = int(runtime_config.get("EMBEDDING_THREAD_BUDGET", "1"))
    # 未設 _MAX 時閘門容量就是上限（settings.gate_capacity_max 預設等於 gate_capacity）。
    capacity_max = int(
        runtime_config.get("EMBEDDING_GATE_CAPACITY_MAX", runtime_config.get("EMBEDDING_GATE_CAPACITY", "1"))
    )

    need = inference_threads(thread_budget, capacity_max)
    safe_ceiling = limit_cpu * SAFETY_MARGIN
    info(
        f"{overlay}: ({thread_budget} − 1) pool workers + {capacity_max} caller threads = {need}; "
        f"limits.cpu={limit_cpu:.2f} (safe ceiling {safe_ceiling:.2f} @ {SAFETY_MARGIN:.0%} margin)"
    )
    if need > safe_ceiling:
        error(
            f"{overlay}: inference threads ({thread_budget} − 1) + {capacity_max} = {need} > safe ceiling "
            f"{safe_ceiling:.2f} (limits.cpu={limit_cpu:.2f} × {SAFETY_MARGIN:.0%}) — lower "
            f"EMBEDDING_THREAD_BUDGET or capacity_max, or raise limits.cpu, before merging."
        )
        return 1
    info(f"OK: {overlay} inference threads within CPU limit safety margin")
    return 0


def evaluate(repo_root: Path) -> int:
    rc = 0
    for overlay in OVERLAYS:
        rc = max(rc, check_overlay(repo_root, overlay))
    return rc


def selftest() -> int:
    """Pure-function selftest — no kustomize/filesystem I/O, mirrors the sibling
    capacity-check scripts' --selftest pattern."""
    unbounded_pod_spec = {
        "containers": [
            {
                "name": "embedding",
                "resources": {"requests": {"cpu": "4", "memory": "5Gi"}},
            }
        ]
    }
    if container_cpu_limits(unbounded_pod_spec) != 0.0:
        error("selftest: expected zero cpu limit for a pod spec with no resources.limits.cpu")
        return 1

    # 呼叫執行緒要算進去：budget 12、容量 3 → 11 + 3 = 14 > 12.6（舊判準只看 12 而放行）。
    if inference_threads(12, 3) <= 14 * SAFETY_MARGIN:
        error("selftest: expected budget 12 + capacity 3 to exceed a 14-core limit's safety margin")
        return 1
    # 兩區現值：budget 12、容量 3、limits.cpu 16 → 11 + 3 = 14 ≤ 14.4。
    if inference_threads(12, 3) > 16 * SAFETY_MARGIN:
        error("selftest: expected budget 12 + capacity 3 to fit a 16-core limit's safety margin")
        return 1
    # 容量 1 時池大小就是總數（呼叫執行緒算第 N 條）。
    if inference_threads(8, 1) != 8:
        error("selftest: expected a single caller to count as one of the pool's own threads")
        return 1

    info("selftest OK")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo-root", type=Path, default=Path("."))
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args(argv)
    if args.selftest:
        return selftest()
    try:
        return evaluate(args.repo_root.resolve())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
