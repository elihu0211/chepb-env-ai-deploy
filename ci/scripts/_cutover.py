"""映像搬到 ghcr.io 期間的明示例外——只在這裡寫一次，兩種例外同一個到期條件。

背景：staging 的映像已在 ghcr.io，prod 要到 docs/cutover-github.md 階段 E（第一次在 GitHub 晉升）才換，
所以 main 上有一段時間同時存在兩種 registry 的引用。這段期間：

1. 讀映像的守門（應用契約、連線標籤、釘 digest 存在性）只驗 ghcr.io 的引用；其他 registry 的專案映像引用
   印 warning 並略過（`legacy_registry_skips_allowed()`）。不靠整體關閉守門。
2. 仍含舊託管平台字樣的檔案列在 PENDING_CUTOVER，`check-no-legacy-platform.py` 對它們放行。

到期條件（自動）：PENDING_CUTOVER 清空——階段 E1 把這些檔案清乾淨後，`check-no-legacy-platform.py` 會要求逐項
移除（已不含字樣的項目算錯誤），清單一空，上面第 1 項的略過就失效：之後任何專案映像不在 ghcr.io，守門直接紅燈。
所以清單只會縮短，E1 合併時為空；不要為了讓守門過而往裡面加檔案。

另外 prod 晉升（prepare-prod-promotion.sh）在清單非空時拒絕執行（--require-complete）：staging 的映像已在 ghcr.io，
晉升會把它們釘進 prod，而 prod 的拉取憑證還在舊 registry。

本檔刻意不寫出舊平台的字樣（守門會查本檔）。
"""

from __future__ import annotations

import sys

# 路徑 → 為什麼還在、階段 E1（docs/cutover-github.md）要做什麼。
PENDING_CUTOVER: dict[str, str] = {
    "apps/base/kustomization.yaml": "kc 的 newName 仍是舊路徑（prod 引用它）；E1 改成 ghcr.io，newTag／digest 與 staging 目前的相同",
    "apps/base/stale-job-reaper/cronjob.yaml": "ci-tool 映像仍是舊路徑（prod 引用它）；E1 改成 ghcr.io，tag@digest 與 staging 目前的相同",
    "apps/overlays/prod/kustomization.yaml": "prod 的 images: 仍是舊 registry 的 digest；E1 以 promote-images.py 寫成 ghcr.io 的 digest，並清掉檔內的舊路徑",
    "apps/overlays/prod/sealed-secrets/chepb-registry-secret.yaml": "拉取憑證仍是舊 registry 的；E1 以 ghcr.io 的 PAT 重新封裝",
    "apps/overlays/staging/kustomization.yaml": "kc、ci-tool 的 `name:` 要與 base 目前的舊路徑對上；E1 與 base 一起改成 ghcr.io 路徑（拿掉 newName）",
    "clusters/staging/image-updater.yaml": "kc 的 manifestTargets name 要與 staging overlay 的 `name:` 一致；E1 一起改成 ghcr.io 路徑",
    "renovate.jsonc": "自建映像的排除規則還要涵蓋 base／prod 的舊路徑；E1 拿掉舊路徑那行",
    "scripts/ops/run-force-sync-moj.sh": "prod 的 backend 映像仍在舊 registry；E1 後兩區都只用 ghcr.io",
    "scripts/ops/run-rename-kb-escaped-documents.sh": "prod 的 backend 映像仍在舊 registry；E1 後兩區都只用 ghcr.io",
}


def legacy_registry_skips_allowed() -> bool:
    """切換例外是否有效：PENDING_CUTOVER 非空。守門據此決定「非 ghcr.io 的專案映像」是 warning 還是錯誤。"""
    return bool(PENDING_CUTOVER)


def warn(script: str, message: str) -> None:
    """略過時的 warning：log 一行，另輸出 GitHub Actions annotation，讓 run 摘要看得到被略過的是什麼。"""
    print(f"[{script}] WARNING: {message}")
    print(f"::warning title=切換期間略過舊 registry 的映像::{message}")


def legacy_registry_skip(overlay: str) -> str | None:
    """overlay 的 backend 映像不在 ghcr.io 時的略過理由；None＝照常驗證（在 ghcr.io，或例外已失效）。

    讀不到 backend 映像（images: 沒有它）時照常往上拋，由呼叫端當成契約取不到處理。
    """
    import _app_contract
    import _registry

    ref = _app_contract.image_ref(overlay)
    host = _registry.split_ref(ref)[0]
    if host == _registry.REGISTRY_HOST or not legacy_registry_skips_allowed():
        return None
    return (
        f"{overlay} 的 backend 映像（{ref}）不在 {_registry.REGISTRY_HOST}，略過它的契約實檢。"
        "prod 在 docs/cutover-github.md 階段 E 晉升到 ghcr.io 後，這個略過隨 PENDING_CUTOVER 清空而失效"
    )


def _selftest() -> int:
    import contextlib
    import os
    import tempfile
    from pathlib import Path

    global PENDING_CUTOVER
    assert isinstance(PENDING_CUTOVER, dict) and all(PENDING_CUTOVER.values()), "每個待處理檔案都要寫理由"
    assert legacy_registry_skips_allowed() == bool(PENDING_CUTOVER)

    saved = PENDING_CUTOVER
    quiet = open(os.devnull, "w")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            on_ghcr, elsewhere = Path(tmp, "a"), Path(tmp, "b")
            for d, repo in ((on_ghcr, "ghcr.io/o/p/backend"), (elsewhere, "registry.example.com/o/p/backend")):
                d.mkdir()
                (d / "kustomization.yaml").write_text(f"images:\n  - {{name: backend, newName: {repo}, newTag: bk-1}}\n")
            PENDING_CUTOVER = {"x": "例外有效"}
            assert legacy_registry_skip(str(on_ghcr)) is None, "在 ghcr.io 的 overlay 一律照常驗"
            assert legacy_registry_skip(str(elsewhere)), "例外有效時，非 ghcr.io 的 overlay 要略過"
            with contextlib.redirect_stderr(quiet):
                assert _require_complete() == 1, "清單非空時晉升要被擋下"
            PENDING_CUTOVER = {}
            assert legacy_registry_skip(str(elsewhere)) is None, "清單清空後略過失效：交給後面的讀映像步驟報錯"
            assert _require_complete() == 0
    finally:
        PENDING_CUTOVER = saved
    print("[_cutover] selftest OK")
    return 0


def _require_complete() -> int:
    """prod 晉升前的檢查：PENDING_CUTOVER 非空就擋下。

    staging 的映像已在 ghcr.io，晉升會把它們釘進 prod，而 prod 的拉取憑證與 base 的映像路徑還在舊 registry——
    沒有先做階段 E1 就晉升，prod 的 pod 會 ImagePullBackOff。
    """
    if not PENDING_CUTOVER:
        return 0
    print(
        "[_cutover] ERROR: 映像切換未完成（PENDING_CUTOVER 還有 "
        f"{len(PENDING_CUTOVER)} 個檔案）：staging 的映像在 ghcr.io，prod 的拉取憑證與映像路徑還在舊 registry，"
        "現在晉升會讓 prod 拉不到映像。先做 docs/cutover-github.md 階段 E1，再晉升：",
        file=sys.stderr,
    )
    for path, reason in PENDING_CUTOVER.items():
        print(f"  - {path}：{reason}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    args = sys.argv[1:]
    sys.exit(_selftest() if args == ["--selftest"] else _require_complete() if args == ["--require-complete"] else 2)
