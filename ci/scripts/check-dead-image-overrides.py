#!/usr/bin/env python3
"""
check-dead-image-overrides.py

staging overlay 的 `images:` 裡，沒有任何渲染出來的工作負載在用的條目是「死條目」：kustomize 對沒比到的
`images:` 條目不報錯、不警告，渲染結果一個字都不變。但 `promote-prod`（ci/release/promote-images.py）會把
staging 的**每一條** `images:` 都拿去解析 registry digest——死條目的 tag 若已不在 registry，晉升就整支 404
失敗，晉升 MR 開不出來，而主線 pipeline 只顯示「有警告」（該 job allow_failure）。

實例（2026-11-05）：楷體衍生映像 `gotenberg`（`14c0c22`）被回退（`0fcf3b3`）時，base 的 Deployment 改回上游
映像，overlay 的 `gotenberg` 條目卻留著、tag `gt-89993af2314e474e` 在 registry 已不存在，之後每一次
`promote-prod` 都 404。

驗渲染結果（不讀應用原始碼）：把 staging 渲染出的所有 `image:` 欄位（含 initContainers、CronJob 範本）去掉
tag／digest 後得到映像 repo，`images:` 每一條的 `newName`（沒寫就用 `name`）都要出現在其中。

只驗 staging：prod 的 `images:` 由 promote-prod 從 staging 整段鏡射寫入，prod 不渲染某些 staging 專屬的
工作負載（例如 `base-image-pin-reconciler`），那種條目在 prod 是正常的死條目，不是缺陷。

Usage:
  python3 ci/scripts/check-dead-image-overrides.py
  python3 ci/scripts/check-dead-image-overrides.py --selftest
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from _np_manifest_lib import kustomize_build

SCRIPT_NAME = "check-dead-image-overrides"
OVERLAY = "apps/overlays/staging"


def image_repo(ref: str) -> str:
    """`reg:5000/a/b:tag@sha256:…` → `reg:5000/a/b`（tag 的冒號一定在最後一個斜線之後）。"""
    ref = ref.split("@", 1)[0]
    colon, slash = ref.rfind(":"), ref.rfind("/")
    return ref[:colon] if colon > slash else ref


def rendered_repos(docs: list[dict[str, Any]]) -> set[str]:
    repos: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "image" and isinstance(value, str):
                    repos.add(image_repo(value))
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(docs)
    return repos


def dead_overrides(images: list[dict[str, Any]], docs: list[dict[str, Any]]) -> list[str]:
    used = rendered_repos(docs)
    errs = []
    for entry in images:
        repo = entry.get("newName") or entry.get("name")
        if repo not in used:
            errs.append(
                f"`images:` 的 {entry.get('name')!r}（→ {repo}）沒有任何渲染出來的工作負載在用：kustomize 不會報錯，"
                "但 promote-prod 仍會去 registry 解析它的 tag，tag 一旦不在就整支晉升 404。移除這一條"
            )
    return errs


def main() -> int:
    images = (yaml.safe_load((Path(OVERLAY) / "kustomization.yaml").read_text(encoding="utf-8")) or {}).get("images") or []
    if not images:
        print(f"[{SCRIPT_NAME}] ERROR: {OVERLAY} 沒有任何 `images:` 條目（守門會空轉）", file=sys.stderr)
        return 1
    errs = dead_overrides(images, kustomize_build(OVERLAY))
    for e in errs:
        print(f"[{SCRIPT_NAME}] ERROR: {OVERLAY}: {e}", file=sys.stderr)
    if not errs:
        print(f"[{SCRIPT_NAME}] ✓ {OVERLAY} 的 {len(images)} 條 `images:` 都有工作負載在用")
    return 1 if errs else 0


def _selftest() -> int:
    def deploy(image: str, init: str | None = None) -> dict[str, Any]:
        spec: dict[str, Any] = {"containers": [{"image": image}]}
        if init:
            spec["initContainers"] = [{"image": init}]
        return {"kind": "Deployment", "spec": {"template": {"spec": spec}}}

    def cron(image: str) -> dict[str, Any]:
        return {"kind": "CronJob", "spec": {"jobTemplate": {"spec": {"template": {"spec": {"containers": [{"image": image}]}}}}}}

    assert image_repo("reg.io/a/b:tag") == "reg.io/a/b"
    assert image_repo("reg.io/a/b:tag@sha256:" + "0" * 64) == "reg.io/a/b"
    assert image_repo("reg.io/a/b@sha256:" + "0" * 64) == "reg.io/a/b"
    assert image_repo("localhost:5000/a/b") == "localhost:5000/a/b", "registry 的 port 不是 tag"
    assert image_repo("localhost:5000/a/b:v1") == "localhost:5000/a/b"
    assert image_repo("busybox") == "busybox"

    live = [{"name": "backend", "newName": "reg.io/x/backend", "newTag": "bk-1"}]
    docs = [deploy("reg.io/x/backend:bk-1@sha256:" + "a" * 64)]
    assert dead_overrides(live, docs) == []
    # 真正發生過的事：base 改回上游映像，overlay 的條目沒人用。
    dead = [*live, {"name": "gotenberg", "newName": "reg.io/x/gotenberg", "newTag": "gt-1"}]
    docs_with_upstream = [*docs, deploy("gotenberg/gotenberg:8@sha256:" + "b" * 64)]
    errs = dead_overrides(dead, docs_with_upstream)
    assert len(errs) == 1 and "gotenberg" in errs[0], errs
    # 只寫 name（沒有 newName）時，用 name 當 repo。
    assert dead_overrides([{"name": "reg.io/x/kc", "newTag": "26"}], [deploy("reg.io/x/kc:26")]) == []
    assert dead_overrides([{"name": "reg.io/x/kc", "newTag": "26"}], [deploy("reg.io/x/other:26")])
    # initContainer 與 CronJob 範本裡的映像也算在用。
    assert dead_overrides(live, [deploy("busybox", init="reg.io/x/backend:bk-1")]) == []
    assert dead_overrides(live, [cron("reg.io/x/backend:bk-1")]) == []
    assert dead_overrides(live, []), "什麼都沒渲染出來時每一條都是死的"
    assert dead_overrides([], docs) == []
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
