#!/usr/bin/env python3
"""prod 晉升唯一改動 prod 映像的地方：由 staging overlay 的 `images:` 產生 prod 的 `images:`，每張釘 digest。

staging 的 `images:` 由 Argo CD Image Updater 寫入，是已在 staging 上線的 tag（kc 另帶 digest）。晉升時把
每個 tag 解析成它此刻指向的 digest，寫成 `newTag: <tag>@<digest>`：prod 在每個 git revision 上都是不可變的
引用，同一 tag 重建（kc 就發生過，舊 digest 隨即被刪）不會改變 prod 跑的映像。staging 已帶 digest 的映像
沿用該 digest，不重新解析。

兩邊的 `images:` 都必須是檔案最後一個頂層鍵；只換掉目標檔從 `images:` 到檔尾的那一段，其餘位元組不動。

用法（從倉庫根）：
  promote-images.py <staging kustomization.yaml> <prod kustomization.yaml>
      寫入；目標有變更時結束碼 0，已相同時 3（呼叫端據此判斷不必晉升）。
  promote-images.py --scan-refs <kustomization.yaml>
      每行印「<name> <repo>@<digest>」，只列 SCANNED_IMAGES（container scan 的對象）。
  promote-images.py --table <kustomization.yaml>
      印 Markdown 表格（映像、newName、tag@digest），給 GitLab Release 的 description。
  promote-images.py --selftest
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import _registry

# 程式碼庫 container-scan 掃的五張自建映像；kc 一併晉升但不在掃描閘門內，與程式碼庫相同
# （kc 由程式碼庫每週的 scan-deployed-images 重掃）。
SCANNED_IMAGES = ("backend", "frontend", "embedding", "basemap", "parse-worker")
UNCHANGED = 3
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def split_images(text: str, where: str) -> tuple[str, str]:
    """回傳（`images:` 之前、`images:` 到檔尾）；`images:` 不是最後一個頂層鍵就報錯。"""
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip("\n") == "images:"]
    if len(starts) != 1:
        raise ValueError(f"{where}：應有剛好一行頂層 `images:`，實際 {len(starts)}")
    later = [line for line in lines[starts[0] + 1 :] if line.strip() and not line.startswith((" ", "#"))]
    if later:
        raise ValueError(f"{where}：`images:` 之後還有頂層鍵 {later[0].strip()!r}，不能整段取代")
    return "".join(lines[: starts[0]]), "".join(lines[starts[0] :])


def pinned_images(staging_text: str, resolve: Callable[[str], str]) -> list[dict[str, str]]:
    """staging 的每張映像 → {name, newName, newTag: <tag>@<digest>}。"""
    out = []
    for img in (yaml.safe_load(staging_text) or {}).get("images") or []:
        name, repo = img["name"], img.get("newName") or img["name"]
        tag, _, pinned = str(img.get("newTag") or "").partition("@")
        if not tag:
            raise ValueError(f"staging 的 {name} 沒有 newTag")
        dig = img.get("digest") or pinned or resolve(f"{repo}:{tag}")
        if not _DIGEST.match(dig):
            raise ValueError(f"{name} 的 digest {dig!r} 格式不對")
        out.append({"name": name, "newName": repo, "newTag": f"{tag}@{dig}"})
    missing = [n for n in SCANNED_IMAGES if n not in {i["name"] for i in out}]
    if missing:
        raise ValueError(f"staging 的 images: 缺 {missing}")
    return out


def render_block(images: list[dict[str, str]]) -> str:
    return "images:\n" + "".join(
        f"  - name: {i['name']}\n    newName: {i['newName']}\n    newTag: {i['newTag']}\n" for i in images
    )


def promote(staging_text: str, prod_text: str, resolve: Callable[[str], str]) -> str:
    head, _ = split_images(prod_text, "prod")
    split_images(staging_text, "staging")
    return head + render_block(pinned_images(staging_text, resolve))


def scan_refs(text: str) -> list[tuple[str, str]]:
    images = {i["name"]: i for i in (yaml.safe_load(text) or {}).get("images") or []}
    refs = []
    for name in SCANNED_IMAGES:
        _, _, dig = str((images.get(name) or {}).get("newTag") or "").partition("@")
        if not _DIGEST.match(dig):
            raise ValueError(f"{name} 的 newTag 沒有釘 digest")
        refs.append((name, f"{images[name].get('newName') or name}@{dig}"))
    return refs


def table(text: str) -> str:
    rows = [
        f"| {i['name']} | {i.get('newName') or i['name']} | `{i.get('newTag')}{'@' + i['digest'] if i.get('digest') else ''}` |"
        for i in (yaml.safe_load(text) or {}).get("images") or []
    ]
    return "| 映像 | repository | tag@digest |\n|------|------------|------------|\n" + "\n".join(rows) + "\n"


def _selftest() -> int:
    d1, d2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64
    staging = "kind: Kustomization\n# 註解\nimages:\n" + "".join(
        f"  - name: {n}\n    newName: r/{n}\n    newTag: t-{n}\n" for n in SCANNED_IMAGES
    ) + f"  - name: r/kc\n    newTag: 26\n    digest: {d2}\n    newName: r/kc\n"
    prod = "kind: Kustomization\nresources: [a]\n# 舊註解\nimages:\n  - name: backend\n    newTag: old\n"
    seen: list[str] = []

    def resolve(ref: str) -> str:
        seen.append(ref)
        return d1

    out = promote(staging, prod, resolve)
    assert out.startswith("kind: Kustomization\nresources: [a]\n# 舊註解\nimages:\n  - name: backend\n"), out
    assert f"    newTag: t-backend@{d1}\n" in out and f"  - name: r/kc\n    newName: r/kc\n    newTag: 26@{d2}\n" in out
    assert "r/kc:26" not in seen, "已帶 digest 的映像不得重新解析"
    assert promote(staging, out, resolve) == out
    assert promote(staging.replace("t-frontend", f"t-frontend@{d2}"), prod, resolve).count(f"t-frontend@{d2}") == 1
    assert scan_refs(out) == [(n, f"r/{n}@{d1}") for n in SCANNED_IMAGES]
    for bad in ("images:\n  - name: a\nresources: [b]\n", "kind: K\n"):
        try:
            promote(staging, bad, resolve)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} 必須報錯，不能整段取代")
    try:
        promote(staging, prod, lambda _r: "latest")
    except ValueError:
        pass
    else:
        raise AssertionError("解析出非 digest 必須報錯")
    try:
        scan_refs(prod)
    except ValueError:
        pass
    else:
        raise AssertionError("沒釘 digest 必須報錯")
    assert table(out).splitlines()[2] == f"| backend | r/backend | `t-backend@{d1}` |", table(out)
    assert f"`26@{d2}`" in table(staging), "staging 的 newTag＋digest 要合成 tag@digest"
    print("[promote-images] selftest OK")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--selftest"]:
        return _selftest()
    if len(argv) == 2 and argv[0] == "--table":
        print(table(Path(argv[1]).read_text(encoding="utf-8")), end="")
        return 0
    if len(argv) == 2 and argv[0] == "--scan-refs":
        for name, ref in scan_refs(Path(argv[1]).read_text(encoding="utf-8")):
            print(name, ref)
        return 0
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    src, dst = Path(argv[0]), Path(argv[1])
    before = dst.read_text(encoding="utf-8")
    after = promote(src.read_text(encoding="utf-8"), before, _registry.digest)
    if after == before:
        print(f"{dst} 的 images: 已是 {src} 這組映像")
        return UNCHANGED
    dst.write_text(after, encoding="utf-8")
    print(f"已把 {src} 的 images: 釘 digest 後寫入 {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
