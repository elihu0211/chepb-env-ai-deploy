"""部署清單驗證腳本共用的路徑——「清單在哪裡」只在這裡寫一次。

路徑是相對於倉庫根（執行時的 cwd）：腳本一律從倉庫根執行（CI、`git rev-parse --show-toplevel`
皆然），子程序（kustomize、git）也以倉庫根為 cwd。

直接執行時把 Argo CD 的 source path 換成本庫路徑（給 shell 腳本用）：

    printf '%s\\n' infra/k8s/apps/overlays/prod | python3 ci/scripts/_paths.py local-source
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

# 本檔位於 <倉庫根>/ci/scripts/。
REPO_ROOT = Path(__file__).resolve().parents[2]

# 清單樹（相對倉庫根）。走訪「所有清單」的守門只看這幾個目錄：倉庫根另有 ci/、tests/、
# CI 的 rendered/ 等非清單的 YAML，不能整棵 rglob。
MANIFEST_DIRS: tuple[Path, ...] = (
    Path("apps"),
    Path("infrastructure"),
    Path("clusters"),
    Path("components"),
    Path("capacity"),
    Path("vendor"),
)

# Argo CD Application／ApplicationSet 的 source path 仍指向程式碼庫的 `infra/k8s/...`
# （切換到本庫前叢集維持原狀）。守門讀 Application 時用這張表換成本庫路徑；
# 由長到短比對前綴。切換 repoURL／path 後整張表與 local_source() 一併刪除。
LEGACY_SOURCE_PATHS: tuple[tuple[str, str], ...] = (
    ("infra/k8s/apps/base/langfuse-prod", "apps/overlays/prod/langfuse"),
    ("infra/k8s/apps/base/langfuse", "apps/overlays/staging/langfuse"),
    ("infra/k8s/argocd-clusters", "clusters"),
    ("infra/k8s/argocd", "clusters/base"),
    ("infra/k8s/sealed-secrets/chart", "vendor/sealed-secrets-chart"),
    ("infra/k8s/apps", "apps"),
    ("infra/k8s/infrastructure", "infrastructure"),
    ("infra/k8s/components", "components"),
)


def local_source(path: str) -> str:
    """Argo CD source path → 本庫路徑；不在表內的原樣傳回。"""
    path = path.rstrip("/")
    for old, new in LEGACY_SOURCE_PATHS:
        if path == old or path.startswith(old + "/"):
            return new + path[len(old):]
    return path


def manifest_files(root: Path | str = ".", pattern: str = "*.yaml") -> Iterator[Path]:
    """依序列出 MANIFEST_DIRS 底下符合 pattern 的檔案。"""
    for d in MANIFEST_DIRS:
        base = Path(root) / d
        if base.is_dir():
            yield from sorted(base.rglob(pattern))


if __name__ == "__main__":
    if sys.argv[1:] != ["local-source"]:
        print("用法：python3 ci/scripts/_paths.py local-source < paths", file=sys.stderr)
        sys.exit(2)
    for line in sys.stdin:
        if line.strip():
            print(local_source(line.strip()))
