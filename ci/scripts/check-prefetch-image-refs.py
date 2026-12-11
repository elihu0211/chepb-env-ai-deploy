#!/usr/bin/env python3
"""預拉要等的映像字串必須等於工作負載，而且這個 Job 自己不下載。

overlay 的 images: 先改寫 Deployment／StatefulSet，replacements 再把那個字串抄進
Job 的 env 和 chepb-prefetch-request。抄漏會讓 puller 去拉一個不存在的名字。
Job 的 image 若被改成應用映像，kubelet 會在 hook 裡拉數 GB，Pod 一被刪進度就沒了。
下載在 monitoring 的 chepb-image-puller；這裡掛 hostPath 會被 baseline 拒絕。

Usage:
  python3 ci/scripts/check-prefetch-image-refs.py
  python3 ci/scripts/check-prefetch-image-refs.py --selftest
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from _np_manifest_lib import APP_OVERLAYS, kustomize_build
from _paths import REPO_ROOT

SCRIPT_NAME = "check-prefetch-image-refs"
JOB = "chepb-prefetch-images"
# 低於 cluster-deploy 的 controller.sync.timeout.seconds（3600）。
# 再高，operation 走 Terminating，那條路徑不 retry，下載就停在這一輪。
YIELD_SECONDS = 3000
# 節點上已有的那張（containerd 清理 CronJob 同一 digest）。不是應用映像。
RUNNER = (
    "ghcr.io/k3s-io/k3s:v1.36.2-k3s1"
    "@sha256:6a47cea22c4b834d4ba72c89d291696b79ebe406251f90b446e4dff03513dd87"
)
SOURCES = (
    ("IMAGE_KC", "kc", "StatefulSet", "chepb-keycloak", "keycloak"),
    ("IMAGE_FRONTEND", "frontend", "Deployment", "chepb-frontend", "frontend"),
    ("IMAGE_BASEMAP", "basemap", "Deployment", "chepb-basemap", "basemap"),
    ("IMAGE_BACKEND", "backend", "Deployment", "chepb-backend", "backend"),
    ("IMAGE_PARSE_WORKER", "parse_worker", "Deployment", "chepb-parse-worker-oversize", "parse-worker"),
    ("IMAGE_EMBEDDING", "embedding", "Deployment", "chepb-embedding", "embedding"),
)


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


def _find(docs: list[dict[str, Any]], kind: str, name: str) -> dict[str, Any] | None:
    return next(
        (d for d in docs if d.get("kind") == kind and (d.get("metadata") or {}).get("name") == name),
        None,
    )


def _container(doc: dict[str, Any], name: str) -> dict[str, Any]:
    for c in ((doc.get("spec") or {}).get("template") or {}).get("spec", {}).get("containers") or []:
        if c.get("name") == name:
            return c
    return {}


def _env(container: dict[str, Any], name: str) -> str | None:
    for item in container.get("env") or []:
        if item.get("name") == name:
            return item.get("value")
    return None


def check_docs(docs: list[dict[str, Any]], where: str) -> list[str]:
    errs: list[str] = []
    job = _find(docs, "Job", JOB)
    if job is None:
        return [f"{where}: missing {JOB}"]
    spec = job.get("spec") or {}
    if spec.get("activeDeadlineSeconds") != YIELD_SECONDS:
        errs.append(
            f"{where}: activeDeadlineSeconds={spec.get('activeDeadlineSeconds')} "
            f"必須是 {YIELD_SECONDS}（低於全域 sync timeout，下載才會換輪接著下）"
        )
    pull = _container(job, "pull")
    if pull.get("image") != RUNNER:
        errs.append(f"{where}: pull image={pull.get('image')!r}，kubelet 不該去拉應用映像")
    sec = pull.get("securityContext") or {}
    if sec.get("runAsNonRoot") is not True:
        errs.append(f"{where}: 等待容器應以 non-root 跑，下載不在這個 Pod")
    volumes = ((job.get("spec") or {}).get("template") or {}).get("spec", {}).get("volumes") or []
    if any("hostPath" in (v or {}) for v in volumes):
        errs.append(f"{where}: 等待 Job 不能掛 hostPath（baseline 會拒，而且下載不在這裡）")
    request = _find(docs, "ConfigMap", "chepb-prefetch-request")
    req_data = (request or {}).get("data") or {}
    for env_name, key, kind, name, container in SOURCES:
        src = _find(docs, kind, name)
        if src is None:
            errs.append(f"{where}: missing {kind}/{name}")
            continue
        want = _container(src, container).get("image")
        got = _env(pull, env_name)
        if not want or got != want or got in (None, "", "REPLACE"):
            errs.append(f"{where}: {env_name}={got!r}，{kind}/{name} 的 image 是 {want!r}")
        if req_data.get(key) != want:
            errs.append(f"{where}: request.{key}={req_data.get(key)!r}，{kind}/{name} 的 image 是 {want!r}")
    lanes = []
    for lane in ("chepb-parse-worker", "chepb-parse-worker-oversize", "chepb-parse-worker-vision"):
        doc = _find(docs, "Deployment", lane)
        if doc is None:
            errs.append(f"{where}: missing Deployment/{lane}")
            continue
        lanes.append(_container(doc, "parse-worker").get("image"))
    if lanes and any(img != lanes[0] for img in lanes):
        errs.append(f"{where}: 三個 parse-worker 通道的映像不一致：{lanes}")
    script = ""
    wait_ann: dict[str, str] = {}
    for doc in docs:
        if doc.get("kind") != "ConfigMap":
            continue
        if not str((doc.get("metadata") or {}).get("name", "")).startswith("chepb-prefetch-wait"):
            continue
        script = ((doc.get("data") or {}).get("wait.sh")) or ""
        wait_ann = ((doc.get("metadata") or {}).get("annotations")) or {}
    if "chepb-prefetch-status" not in script:
        errs.append(f"{where}: wait.sh 沒有讀 chepb-prefetch-status")
    if "ctr images pull" in script or "hostPath" in script:
        errs.append(f"{where}: wait.sh 不該自己拉映像或掛 hostPath")
    # 生成的 ConfigMap 不會繼承 Job 的 hook。沒標成更早的 PreSync，Job 會掛到一個還沒建立的名字。
    if wait_ann.get("argocd.argoproj.io/hook") != "PreSync":
        errs.append(f"{where}: wait 腳本 ConfigMap 必須是 PreSync hook")
    if wait_ann.get("argocd.argoproj.io/sync-wave") != "-1":
        errs.append(f"{where}: wait 腳本 ConfigMap 必須在 Job 之前的 wave -1")
    return errs


def run_shell_tests() -> int:
    test = REPO_ROOT / "apps/base/image-prefetch/wait_test.sh"
    proc = subprocess.run(["sh", str(test)], check=False, cwd=REPO_ROOT)
    return proc.returncode


def selftest() -> int:
    if run_shell_tests() != 0:
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "dep.yaml").write_text(
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: chepb-backend\n"
            "spec:\n  template:\n    spec:\n      containers:\n"
            "        - name: backend\n          image: backend\n",
            encoding="utf-8",
        )
        (root / "job.yaml").write_text(
            "apiVersion: batch/v1\nkind: Job\nmetadata:\n  name: chepb-prefetch-images\n"
            "spec:\n  template:\n    spec:\n      containers:\n"
            "        - name: pull\n          image: keep\n          env:\n"
            "              - name: IMAGE_BACKEND\n                value: REPLACE\n",
            encoding="utf-8",
        )
        # images: 必須是最後一個頂層鍵（promote-images.py）。replacements 寫在前面
        # 仍要看到改寫後的 tag。
        (root / "kustomization.yaml").write_text(
            "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\n"
            "resources: [dep.yaml, job.yaml]\n"
            "replacements:\n"
            "  - source:\n"
            "      kind: Deployment\n"
            "      name: chepb-backend\n"
            "      fieldPath: spec.template.spec.containers.[name=backend].image\n"
            "    targets:\n"
            "      - select:\n"
            "          kind: Job\n"
            "          name: chepb-prefetch-images\n"
            "        fieldPaths:\n"
            "          - spec.template.spec.containers.[name=pull].env.[name=IMAGE_BACKEND].value\n"
            "images:\n"
            "  - name: backend\n"
            "    newName: ghcr.io/example/backend\n"
            "    newTag: from-images\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            ["kustomize", "build", str(root)],
            check=False,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            error(proc.stderr)
            return 1
        docs = list(yaml.safe_load_all(proc.stdout))
        job = _find(docs, "Job", JOB)
        got = _env(_container(job or {}, "pull"), "IMAGE_BACKEND")
        if got != "ghcr.io/example/backend:from-images":
            error(f"selftest: replacements 抄到 {got!r}，images: 在最後一個鍵時仍應抄到改寫後的 tag")
            return 1
    info("selftest OK")
    return 0


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    if run_shell_tests() != 0:
        return 1
    errs: list[str] = []
    for overlay in APP_OVERLAYS:
        docs = kustomize_build(str(REPO_ROOT / overlay), allow_standalone_kustomize=True)
        errs.extend(check_docs(docs, overlay))
    if errs:
        for line in errs:
            error(line)
        return 1
    info(f"OK: {', '.join(APP_OVERLAYS)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
