#!/usr/bin/env python3
"""Argo CD Application 引用的 Helm chart，要能用該 Application 自己的 values 渲染出來。

── 為什麼要有這支 ─────────────────────────────────────────────────────────────
Renovate 升 chart 版本時，PR 只改 `targetRevision`。validate-kustomize／kubeconform 只看
本庫的 kustomize 輸出，Application 裡 `chart:` 來源是 Argo CD 的 repo-server 在叢集上才渲染，
所以升版 PR 的 CI 永遠是綠燈。合併後渲染失敗，Argo 回報 ComparisonError、同步狀態變 Unknown
（2026-11-16：langfuse chart v1→v2 要求叢集有 ClickHouse operator CRD，staging 因此失去同步）。

這支守門在 PR 階段做 repo-server 會做的事：`helm template`，用 Application 的 releaseName、
namespace、valuesObject 與釘住的版本。渲染失敗就擋下合併。

不傳 `--api-versions`：叢集沒有的 CRD，chart 的 CRD 檢查就該在這裡失敗，不是上線後才失敗。

`--out <目錄>`：另把每個渲染結果寫成一個檔案，供 list-deployed-images.sh 抽映像給 `audit` 掃描。

需要網路（從 chart repo 下載）與 helm（CI 的 alpine/k8s 映像內建）。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import yaml
from _paths import manifest_files

HELM_TIMEOUT_S = 180


def helm_chart_sources(doc: dict) -> Iterator[dict]:
    """Application 的 spec 底下，帶 `chart` 的來源（單一 source 或 sources 列表）。"""
    if not isinstance(doc, dict) or doc.get("kind") != "Application":
        return
    spec = doc.get("spec") or {}
    sources = spec.get("sources") or ([spec["source"]] if spec.get("source") else [])
    for src in sources:
        if isinstance(src, dict) and src.get("chart"):
            yield src


def helm_args(app: dict, src: dict, values_file: str) -> list[str]:
    """與 Argo CD repo-server 等價的 helm template 參數。"""
    helm = src.get("helm") or {}
    ns = (app.get("spec", {}).get("destination") or {}).get("namespace") or "default"
    release = helm.get("releaseName") or app["metadata"]["name"]
    return [
        "helm",
        "template",
        release,
        src["chart"],
        "--repo",
        src["repoURL"],
        "--version",
        str(src["targetRevision"]),
        "--namespace",
        ns,
        "--values",
        values_file,
        "--include-crds",
    ]


def render(app: dict, src: dict) -> tuple[str, str | None]:
    """回（渲染結果, 錯誤訊息）；成功時錯誤訊息為 None。"""
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as vf:
        yaml.safe_dump((src.get("helm") or {}).get("valuesObject") or {}, vf)
        vf.flush()
        try:
            r = subprocess.run(
                helm_args(app, src, vf.name),
                capture_output=True,
                text=True,
                timeout=HELM_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            return "", f"helm template 逾時（{HELM_TIMEOUT_S}s）"
    return r.stdout, None if r.returncode == 0 else r.stderr.strip()


def selftest() -> int:
    app = {
        "kind": "Application",
        "metadata": {"name": "x-helm"},
        "spec": {
            "destination": {"namespace": "ns1"},
            "sources": [
                {"repoURL": "ssh://git/x.git", "path": "p", "targetRevision": "main"},
                {
                    "repoURL": "https://charts.example",
                    "chart": "c",
                    "targetRevision": "1.2.3",
                    "helm": {"releaseName": "rel", "valuesObject": {"a": 1}},
                },
            ],
        },
    }
    found = list(helm_chart_sources(app))
    assert len(found) == 1 and found[0]["chart"] == "c", "只該挑出帶 chart 的來源"
    args = helm_args(app, found[0], "/v.yaml")
    assert args[2:4] == ["rel", "c"] and "--namespace" in args and "ns1" in args
    assert args[args.index("--version") + 1] == "1.2.3"
    # 沒有 releaseName 時退回 Application 名稱（與 Argo CD 行為一致）
    del found[0]["helm"]["releaseName"]
    assert helm_args(app, found[0], "/v.yaml")[2] == "x-helm"
    # 非 Application 與沒有 chart 的來源都不碰
    assert not list(helm_chart_sources({"kind": "ConfigMap"}))
    assert not list(helm_chart_sources({"kind": "Application", "spec": {"source": {"path": "p"}}}))
    print("selftest ok")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    args = sys.argv[1:]
    out_dir = None
    if "--out" in args:
        i = args.index("--out")
        out_dir = Path(args[i + 1])
        del args[i : i + 2]
    root = Path(args[0]) if args else Path(".")
    checked = 0
    failures: list[str] = []
    for f in manifest_files(root):
        for doc in yaml.safe_load_all(f.read_text()):
            for src in helm_chart_sources(doc):
                checked += 1
                label = f"{f}: {src['chart']}@{src['targetRevision']}"
                manifest, err = render(doc, src)
                if err:
                    failures.append(f"{label}\n{err}")
                    continue
                print(f"ok  {label}")
                if out_dir:
                    # 流水號：兩區是同名 chart，不能互相覆蓋。
                    (out_dir / f"{checked:02d}-{src['chart']}.yaml").write_text(manifest)
    if not checked:
        print("❌ 找不到任何 Helm chart 來源——守門失效或清單搬動，請確認 clusters/ 的 Application")
        return 1
    for msg in failures:
        print(f"❌ helm template 失敗：{msg}\n")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
