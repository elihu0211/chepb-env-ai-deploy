#!/usr/bin/env python3
"""
check-pinned-image-digests-exist.py

清單裡釘著 `<本專案 registry>/<name>[:<tag>]@sha256:<digest>` 的映像，那個 digest 的 manifest 必須仍在 registry。

為什麼要驗：pod 拉的是 digest，不是 tag。固定 tag 被重推後，舊 digest 成為無 tag 孤兒、被 registry 清理，
之後 pod 重建就 ImagePullBackOff（2026-10-12 事故，staging 實際中招）。清單本身渲染、kubeconform、
所有靜態守門都綠，只有問 registry 才知道。只問 tag 也不夠：tag 還在但已指向別的 digest 時照樣漏掉。

範圍：渲染結果（RENDER_OUT，預設 rendered/；不存在就自己渲染 APP_OVERLAYS＋INFRA_OVERLAYS）裡出現的
本專案映像。第三方映像（docker.io、其他組織的 ghcr.io 等）不在這裡驗：它們不是我們推的，也不會被我們的清理刪掉。
`images:` 的 `newTag: <tag>@<digest>` 與 `digest:` 兩種寫法渲染後都會變成完整 ref，所以驗渲染而不是驗原始檔。

只驗 ghcr.io 的引用。切換期間（_cutover.py）prod 還引用舊 registry 的專案映像：這些印 warning 並略過，不靠整體
關閉守門；例外隨 _cutover.PENDING_CUTOVER 清空而失效，之後任何非 ghcr.io 的專案映像釘 digest 引用都會紅燈。

結束碼：0 全部在；1 有 digest 不在 registry；2 讀不到 registry（認證／連線，無法確認不算通過）。
認證見 _registry.py。

Usage:
  python3 ci/scripts/check-pinned-image-digests-exist.py
  python3 ci/scripts/check-pinned-image-digests-exist.py --selftest
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import _cutover
import _registry
from _np_manifest_lib import APP_OVERLAYS, INFRA_OVERLAYS
from _paths import REPO_ROOT

SCRIPT_NAME = "check-pinned-image-digests-exist"
PROJECT_REGISTRY = "ghcr.io/kmenv/chepb-env-ai"
# 本專案自建的映像名（repo 路徑最後一段）：用來認出「不在 PROJECT_REGISTRY 的專案映像」，與第三方映像區分。
PROJECT_IMAGE_NAMES = ("backend", "frontend", "embedding", "basemap", "parse-worker", "kc", "ci-tool")
PINNED = re.compile(
    re.escape(PROJECT_REGISTRY) + r"/[A-Za-z0-9._/-]+(?::[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}"
)
_ANY_PINNED = re.compile(r"[a-z0-9][a-z0-9.-]*(?::[0-9]+)?/[A-Za-z0-9._/-]+(?::[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}")


def pinned_refs(text: str) -> set[str]:
    return set(PINNED.findall(text))


def other_registry_project_refs(text: str) -> set[str]:
    """釘 digest、名稱是本專案自建映像、但不在 PROJECT_REGISTRY 的引用（切換期間的舊 registry）。"""
    out = set()
    for ref in _ANY_PINNED.findall(text):
        repo = ref.partition("@")[0]
        last = repo.rsplit("/", 1)[-1]
        if ":" in last:
            repo = repo.rsplit(":", 1)[0]
            last = last.split(":", 1)[0]
        if not repo.startswith(PROJECT_REGISTRY + "/") and last in PROJECT_IMAGE_NAMES:
            out.add(ref)
    return out


def report_other_registry(refs: set[str]) -> int:
    """非 ghcr.io 的專案映像引用：切換例外有效時 warning 並略過（0），否則報錯（1）。"""
    if not refs:
        return 0
    if _cutover.legacy_registry_skips_allowed():
        _cutover.warn(
            SCRIPT_NAME,
            f"略過 {len(refs)} 個不在 {PROJECT_REGISTRY} 的專案映像引用（prod 要到 docs/cutover-github.md 階段 E 才換）："
            + "、".join(sorted(refs)),
        )
        return 0
    for ref in sorted(refs):
        print(f"[{SCRIPT_NAME}] ERROR: 專案映像不在 {PROJECT_REGISTRY}：{ref}", file=sys.stderr)
    return 1


def _rendered_text() -> str:
    out = Path(os.environ.get("RENDER_OUT") or REPO_ROOT / "rendered")
    if out.is_dir() and any(out.rglob("*.yaml")):
        return "\n".join(p.read_text(encoding="utf-8") for p in sorted(out.rglob("*.yaml")))
    chunks = []
    for overlay in (*APP_OVERLAYS, *INFRA_OVERLAYS):
        proc = subprocess.run(["kubectl", "kustomize", overlay], capture_output=True, text=True, cwd=REPO_ROOT)
        if proc.returncode != 0:
            raise SystemExit(f"[{SCRIPT_NAME}] kustomize 渲染 {overlay} 失敗：{proc.stderr.strip()}")
        chunks.append(proc.stdout)
    return "\n".join(chunks)


def run(refs: set[str], exists=_registry.exists) -> int:
    missing: list[str] = []
    unknown: list[str] = []
    for ref in sorted(refs):
        try:
            ok = exists(ref)
        except _registry.RegistryError as exc:
            print(f"[{SCRIPT_NAME}] ERROR: 無法確認 {ref} 是否存在（registry 認證或連線失敗，不是映像消失）：{exc}", file=sys.stderr)
            unknown.append(ref)
            continue
        if ok:
            print(f"[{SCRIPT_NAME}] ✓ {ref}")
        else:
            missing.append(ref)
    for ref in missing:
        print(
            f"[{SCRIPT_NAME}] ERROR: 清單釘住的映像 digest 不在 registry（pod 重建會 ImagePullBackOff）：{ref}\n"
            "  常見原因：同一個 tag 被重推，舊 digest 成了無 tag 孤兒。用 registry 目前的 digest 重釘"
            "（先確認內容相同），不要重推既有 tag。",
            file=sys.stderr,
        )
    if missing:
        return 1
    if unknown:
        return 2
    print(f"[{SCRIPT_NAME}] 釘 digest 的本專案映像 {len(refs)} 張，全部仍在 registry。")
    return 0


def _selftest() -> int:
    d1, d2 = "a" * 64, "b" * 64
    base = PROJECT_REGISTRY
    text = f"""
    image: {base}/kc:26.7.0-events-0.57@sha256:{d1}
    image: "{base}/backend@sha256:{d2}"
    image: {base}/frontend:fe-1
    image: docker.io/library/busybox:1@sha256:{d1}
    image: {base}/kc:26.7.0-events-0.57@sha256:{d1}
    """
    refs = pinned_refs(text)
    assert refs == {
        f"{base}/kc:26.7.0-events-0.57@sha256:{d1}",
        f"{base}/backend@sha256:{d2}",
    }, refs  # 無 digest 的 tag、第三方映像不納入；重複去重；tag 與純 digest 兩種寫法都抓到

    # 不在 PROJECT_REGISTRY 的專案映像：以名稱認出；第三方映像、已在 PROJECT_REGISTRY 的引用都不算
    other_text = f"""
    image: registry.example.com/o/p/backend:bk-1@sha256:{d1}
    image: registry.example.com/o/p/kc@sha256:{d2}
    image: localhost:5000/ci-tool:ct-1@sha256:{d1}
    image: {base}/backend@sha256:{d2}
    image: docker.io/library/busybox:1@sha256:{d1}
    image: ghcr.io/cloudnative-pg/postgresql:18.6@sha256:{d1}
    """
    assert other_registry_project_refs(other_text) == {
        f"registry.example.com/o/p/backend:bk-1@sha256:{d1}",
        f"registry.example.com/o/p/kc@sha256:{d2}",
        f"localhost:5000/ci-tool:ct-1@sha256:{d1}",
    }, other_registry_project_refs(other_text)

    gone = f"{base}/kc:26.7.0-events-0.57@sha256:{d1}"

    def fake(missing_refs=(), broken_refs=()):
        def _exists(ref: str) -> bool:
            if ref in broken_refs:
                raise _registry.RegistryError("HTTP 503")
            return ref not in missing_refs

        return _exists

    quiet = open(os.devnull, "w")
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = quiet
    try:
        assert run(refs, fake()) == 0
        assert run(refs, fake(missing_refs=(gone,))) == 1
        assert run(refs, fake(broken_refs=(gone,))) == 2
        # 有一張不存在、另一張讀不到：不存在優先（確定的壞比不確定的壞更該先看）
        assert run(refs, fake(missing_refs=(gone,), broken_refs=(f"{base}/backend@sha256:{d2}",))) == 1
        # 其他 registry 的專案映像：例外有效是 warning、例外失效（PENDING_CUTOVER 清空）是錯誤
        others = other_registry_project_refs(other_text)
        saved = _cutover.PENDING_CUTOVER
        try:
            _cutover.PENDING_CUTOVER = {"x": "例外有效"}
            assert report_other_registry(others) == 0
            _cutover.PENDING_CUTOVER = {}
            assert report_other_registry(others) == 1
            assert report_other_registry(set()) == 0
        finally:
            _cutover.PENDING_CUTOVER = saved
    finally:
        sys.stdout, sys.stderr = old_out, old_err
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


def main() -> int:
    text = _rendered_text()
    refs = pinned_refs(text)
    other = report_other_registry(other_registry_project_refs(text))
    if not refs:
        print(f"[{SCRIPT_NAME}] ERROR: 渲染結果裡沒有任何釘 digest 的本專案映像——範圍可能變了（或 rendered/ 壞了）", file=sys.stderr)
        return 2
    return run(refs) or other


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
