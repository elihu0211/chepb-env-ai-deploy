#!/usr/bin/env python3
"""
check-pinned-image-digests-exist.py

清單裡釘著 `<本專案 registry>/<name>[:<tag>]@sha256:<digest>` 的映像，那個 digest 的 manifest 必須仍在 registry。

為什麼要驗：pod 拉的是 digest，不是 tag。固定 tag 被重推後，舊 digest 成為無 tag 孤兒、被 registry 清理，
之後 pod 重建就 ImagePullBackOff（2026-10-12 事故，staging 實際中招）。清單本身渲染、kubeconform、
所有靜態守門都綠，只有問 registry 才知道。只問 tag 也不夠：tag 還在但已指向別的 digest 時照樣漏掉。

範圍：渲染結果（RENDER_OUT，預設 rendered/；不存在就自己渲染 APP_OVERLAYS＋INFRA_OVERLAYS）裡出現的
本專案映像。第三方映像（docker.io、ghcr.io 等）不在這裡驗：它們不是我們推的，也不會被我們的清理刪掉。
`images:` 的 `newTag: <tag>@<digest>` 與 `digest:` 兩種寫法渲染後都會變成完整 ref，所以驗渲染而不是驗原始檔。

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
import _registry
from _np_manifest_lib import APP_OVERLAYS, INFRA_OVERLAYS
from _paths import REPO_ROOT

SCRIPT_NAME = "check-pinned-image-digests-exist"
PROJECT_REGISTRY = "registry.gitlab.com/thuaisse-lab/chepb-1150011621"
PINNED = re.compile(
    re.escape(PROJECT_REGISTRY) + r"/[A-Za-z0-9._/-]+(?::[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}"
)


def pinned_refs(text: str) -> set[str]:
    return set(PINNED.findall(text))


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
    finally:
        sys.stdout, sys.stderr = old_out, old_err
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


def main() -> int:
    refs = pinned_refs(_rendered_text())
    if not refs:
        print(f"[{SCRIPT_NAME}] ERROR: 渲染結果裡沒有任何釘 digest 的本專案映像——範圍可能變了（或 rendered/ 壞了）", file=sys.stderr)
        return 2
    return run(refs)


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
