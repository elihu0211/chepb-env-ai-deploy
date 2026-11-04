#!/usr/bin/env python3
"""比對程式碼庫 `infra/k8s/` 與本庫的渲染結果：搬家不得改變任何一個資源。

對舊樹裡每個有 kustomization.yaml 的目錄，各自在舊樹與本庫的對應位置（LEGACY_DIRS）跑
`kubectl kustomize`，逐位元組比對輸出。正式區（TWCC）切換到本庫前用它確認兩邊同一份清單；
切換後刪除本檔。

`clusters/` 的 Argo CD 物件已指向本庫，與舊樹的差異只在 repoURL、path、targetRevision 與本庫
新增的物件，這幾個目錄一定列為差異，逐行看過即可。

用法（從本庫根執行；需要程式碼庫的本機 clone）：

  python3 ci/scripts/compare-legacy-render.py <程式碼庫路徑> [<ref>，預設 origin/main]

結束碼：0 全部相同；1 有差異或任一邊建不起來；2 用法錯誤。
"""

from __future__ import annotations

import difflib
import subprocess
import sys
import tarfile
import tempfile
from io import BytesIO
from pathlib import Path

from _paths import REPO_ROOT

# 舊樹目錄 → 本庫目錄，由長到短比對前綴。
LEGACY_DIRS: tuple[tuple[str, str], ...] = (
    ("infra/k8s/apps/base/langfuse-prod", "apps/overlays/prod/langfuse"),
    ("infra/k8s/apps/base/langfuse", "apps/overlays/staging/langfuse"),
    ("infra/k8s/argocd-clusters/twcc", "clusters/prod"),
    ("infra/k8s/argocd-clusters", "clusters"),
    ("infra/k8s/argocd", "clusters/base"),
    ("infra/k8s/apps", "apps"),
    ("infra/k8s/infrastructure", "infrastructure"),
    ("infra/k8s/components", "components"),
)


def local_dir(path: str) -> str:
    for old, new in LEGACY_DIRS:
        if path == old or path.startswith(old + "/"):
            return new + path[len(old):]
    return path

# 舊樹裡只被上層 overlay 引用、本庫已攤平進上層的目錄：沒有對應位置，由上層的比對涵蓋。
FLATTENED = {"infra/k8s/infrastructure/overlays/prod/infra": "infra/k8s/infrastructure/overlays/prod"}


def render(path: Path) -> tuple[bool, str]:
    proc = subprocess.run(["kubectl", "kustomize", str(path)], capture_output=True, text=True)
    return proc.returncode == 0, proc.stdout if proc.returncode == 0 else proc.stderr


def main(argv: list[str]) -> int:
    if len(argv) not in (1, 2):
        print(__doc__, file=sys.stderr)
        return 2
    app_repo, ref = Path(argv[0]), argv[1] if len(argv) == 2 else "origin/main"
    archive = subprocess.run(["git", "-C", str(app_repo), "archive", ref, "infra/k8s"], capture_output=True)
    if archive.returncode != 0:
        print(archive.stderr.decode(), file=sys.stderr)
        return 2
    sha = subprocess.run(["git", "-C", str(app_repo), "rev-parse", ref], capture_output=True, text=True).stdout.strip()

    with tempfile.TemporaryDirectory() as tmp:
        old_root = Path(tmp)
        tarfile.open(fileobj=BytesIO(archive.stdout)).extractall(old_root, filter="data")
        old_dirs = sorted(
            str(k.parent.relative_to(old_root))
            for k in (old_root / "infra/k8s").rglob("kustomization.yaml")
            if "sealed-secrets/chart" not in str(k)
        )
        print(f"舊樹：{app_repo}@{sha[:12]}，{len(old_dirs)} 個 kustomization 目錄\n")
        failed = 0
        for old in old_dirs:
            if old in FLATTENED:
                print(f"  - {old}  （已攤平進 {local_dir(FLATTENED[old])}，由該列比對）")
                continue
            new = local_dir(old)
            ok_old, out_old = render(old_root / old)
            ok_new, out_new = render(REPO_ROOT / new)
            if not ok_old and not ok_new:
                # Component 等不能單獨建置的目錄：兩邊都建不起來才算一致。
                print(f"  = {old} → {new}  （兩邊皆不可單獨建置）")
                continue
            if ok_old and ok_new and out_old == out_new:
                docs = out_new.count("\n---\n") + 1 if out_new.strip() else 0
                print(f"  ✓ {old} → {new}  （{docs} 份資源，位元組相同）")
                continue
            failed += 1
            print(f"  ✗ {old} → {new}")
            if ok_old and ok_new:
                sys.stdout.writelines(
                    difflib.unified_diff(
                        out_old.splitlines(keepends=True), out_new.splitlines(keepends=True), old, new, n=2
                    )
                )
            else:
                print(f"    舊樹{'成功' if ok_old else '失敗'}、本庫{'成功' if ok_new else '失敗'}：")
                print("    " + (out_new if ok_old else out_old).strip().replace("\n", "\n    ")[:800])
    print(f"\n{'全部相同' if not failed else f'{failed} 個目錄有差異'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
