#!/usr/bin/env python3
"""預拉 Job 的映像字串必須等於工作負載，而且下載是可續傳的 ctr，不是 kubelet。

overlay 的 images: 先改寫 Deployment／StatefulSet，replacements 再把那個字串抄進
Job 的 env。抄漏、抄到 base 的短名、或 Job 自己的 image 被改成應用映像，kustomize
都不會報錯：前者讓 ctr 去拉一個不存在的名字，後者讓 kubelet 在 hook 裡拉數 GB，
Pod 一被刪進度就沒了。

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
RUNNER = "docker.io/rancher/mirrored-library-busybox:1.37.0"
SOURCES = (
    ("IMAGE_KC", "StatefulSet", "chepb-keycloak", "keycloak"),
    ("IMAGE_FRONTEND", "Deployment", "chepb-frontend", "frontend"),
    ("IMAGE_BASEMAP", "Deployment", "chepb-basemap", "basemap"),
    ("IMAGE_BACKEND", "Deployment", "chepb-backend", "backend"),
    ("IMAGE_PARSE_WORKER", "Deployment", "chepb-parse-worker-oversize", "parse-worker"),
    ("IMAGE_EMBEDDING", "Deployment", "chepb-embedding", "embedding"),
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
    labels = ((job.get("spec") or {}).get("template") or {}).get("metadata", {}).get("labels") or {}
    if labels.get("internet-egress") != "true":
        errs.append(f"{where}: 預拉從 Pod 連 ghcr，需要 internet-egress")
    for env_name, kind, name, container in SOURCES:
        src = _find(docs, kind, name)
        if src is None:
            errs.append(f"{where}: missing {kind}/{name}")
            continue
        want = _container(src, container).get("image")
        got = _env(pull, env_name)
        if not want or got != want or got in (None, "", "REPLACE"):
            errs.append(f"{where}: {env_name}={got!r}，{kind}/{name} 的 image 是 {want!r}")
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
    for doc in docs:
        if doc.get("kind") != "ConfigMap":
            continue
        if not str((doc.get("metadata") or {}).get("name", "")).startswith("chepb-prefetch-pull"):
            continue
        script = ((doc.get("data") or {}).get("pull.sh")) or ""
    for flag in ("--local", "--max-concurrent-downloads 1", "--platform linux/amd64"):
        if flag not in script:
            errs.append(f"{where}: pull.sh 缺少 {flag}（沒有它，中斷會丟掉未完成的 layer 或並行打 ghcr）")
    return errs


def run_shell_tests() -> int:
    test = REPO_ROOT / "apps/base/image-prefetch/pull_test.sh"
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
