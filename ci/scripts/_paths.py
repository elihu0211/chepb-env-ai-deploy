"""部署清單驗證腳本共用的路徑——「清單在哪裡」只在這裡寫一次。

路徑是相對於倉庫根（執行時的 cwd）：腳本一律從倉庫根執行（CI、`git rev-parse --show-toplevel`
皆然），子程序（kustomize、git）也以倉庫根為 cwd。
"""

from __future__ import annotations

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


def manifest_files(root: Path | str = ".", pattern: str = "*.yaml") -> Iterator[Path]:
    """依序列出 MANIFEST_DIRS 底下符合 pattern 的檔案。"""
    for d in MANIFEST_DIRS:
        base = Path(root) / d
        if base.is_dir():
            yield from sorted(base.rglob(pattern))

