#!/usr/bin/env python3
"""
check-cnpg-storage-never-shrinks.py

CNPG Cluster 的 `spec.storage.size` 有兩條線，這支都擋（檔名沿用最早那一條，CI／lefthook／測試都引用它）：

1. **只准升不准降**：叢集一旦記下較大的值，admission webhook 就拒絕縮小
   （"can't shrink existing storage from 15Gi to 10Gi"），Argo sync 失敗，同一個 Cluster 的其他變更
   （記憶體、參數）全被卡住。2026-10-29 事故：staging 擴到 15Gi（!4302）後，有人把 overlay 改回 10Gi
   （!4334），sync 失敗 4 次，3Gi 記憶體變更因此遲遲沒套用。
2. **StorageClass 不能擴容就連升也不准**：`chepb-ssd` 是 rancher.io/local-path、`allowVolumeExpansion: false`。
   放大時 CNPG operator 對 PVC 發出擴容請求，被 apiserver 拒絕（"only dynamically provisioned pvc can be
   resized and the storageclass that provisions the pvc must support resize"），reconcile 一路報錯。
   同一次事故裡單實例的 Postgres pod 因 3Gi 記憶體變更被重建，新 pod 要等 reconcile 放行才建得出來，
   Postgres 停機約 14 分鐘（2026-10-29 13:40～13:55Z），LiteLLM 閘道與 run-migrations 跟著告警。
   local-path 不強制容量，PVC 宣告值只是帳面數字（見 check-prod-pvc-capacity.py），放大沒有實質收益、
   只有風險；真的需要更大的碟要走搬遷，不是改這個欄位。判定用渲染出的 StorageClass：基準樹與目前樹
   **都**宣告 `allowVolumeExpansion: true` 才放行，所以「同一個 MR 一邊翻旗標一邊放大」也會被擋（要兩段上線）；
   Cluster 指名的 class 不在渲染結果裡、或沒指名 class（用叢集預設）都算證明不了可擴，保守擋下。

這支比對**渲染結果**：目前樹的 staging／prod 兩份 infrastructure overlay，對上基準樹（預設 origin/main）
渲染出的 Cluster storage.size；比渲染結果而不是比檔案，所以 base／overlay 哪一層改的都抓得到；基準取 main
而不是叢集現值，因為 CI 看不到叢集，而 main 就是 Argo 要同步的目標。範圍是 infrastructure overlay 渲染得出的
Cluster；apps 層沒有 CNPG Cluster，langfuse 的 Cluster 走 ArgoCD helm Application，不在這裡渲染。

另有 `--live`：把 overlay 渲染值也對上**叢集現值**（kubectl 讀 Cluster spec.storage.size；staging＝context default／
namespace chepb-staging，prod＝twcc-prod／chepb），比叢集小就失敗。git 與叢集不一致（例如有人手動改過）只有這樣才
抓得到；CI 沒有叢集連線，所以只在本機／維運時用，連不上 exit 2（跑不了的守門不算通過）。

用法：check-cnpg-storage-never-shrinks.py [--base-ref origin/main] [--live]
自測：check-cnpg-storage-never-shrinks.py --selftest（run-deploy-gates.sh 會跑）
相依：python3 + pyyaml；`kustomize` 在 PATH（或 KUSTOMIZE 環境變數）。
Exit 1：有 Cluster 縮小，或 render 失敗。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

OVERLAYS = ("infrastructure/overlays/staging", "infrastructure/overlays/prod")
_UNITS = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "K": 10**3, "M": 10**6, "G": 10**9, "T": 10**12}


def to_bytes(quantity: str | int) -> int:
    text = str(quantity).strip()
    for unit in sorted(_UNITS, key=len, reverse=True):
        if text.endswith(unit):
            return int(float(text[: -len(unit)]) * _UNITS[unit])
    return int(text)


def cluster_sizes(rendered: str) -> dict[tuple[str, str], int]:
    """{(namespace 或空字串, 名稱): storage.size bytes}；沒有 storage.size 的 Cluster 不列。"""
    out: dict[tuple[str, str], int] = {}
    for doc in yaml.safe_load_all(rendered):
        if (
            not doc
            or doc.get("kind") != "Cluster"
            or not str(doc.get("apiVersion", "")).startswith("postgresql.cnpg.io")
        ):
            continue
        size = (doc.get("spec") or {}).get("storage", {}).get("size")
        if size is not None:
            meta = doc.get("metadata") or {}
            out[(meta.get("namespace", ""), meta["name"])] = to_bytes(size)
    return out


def shrunk(base: dict[tuple[str, str], int], head: dict[tuple[str, str], int]) -> list[str]:
    return [
        f"{ns or '(no namespace)'}/{name}: {base[(ns, name)] / 2**30:g}Gi → {size / 2**30:g}Gi"
        for (ns, name), size in sorted(head.items())
        if (ns, name) in base and size < base[(ns, name)]
    ]


def cluster_storage(rendered: str) -> dict[tuple[str, str], tuple[int, str | None]]:
    """{(namespace 或空字串, 名稱): (storage.size bytes, storageClass 或 None)}；沒有 storage.size 的 Cluster 不列。"""
    out: dict[tuple[str, str], tuple[int, str | None]] = {}
    for doc in yaml.safe_load_all(rendered):
        if (
            not doc
            or doc.get("kind") != "Cluster"
            or not str(doc.get("apiVersion", "")).startswith("postgresql.cnpg.io")
        ):
            continue
        storage = (doc.get("spec") or {}).get("storage") or {}
        if storage.get("size") is not None:
            meta = doc.get("metadata") or {}
            out[(meta.get("namespace", ""), meta["name"])] = (to_bytes(storage["size"]), storage.get("storageClass"))
    return out


def expandable_classes(rendered: str) -> set[str]:
    """渲染結果裡明寫 `allowVolumeExpansion: true` 的 StorageClass 名稱。沒寫＝預設 false，不在內。"""
    return {
        doc["metadata"]["name"]
        for doc in yaml.safe_load_all(rendered)
        if doc and doc.get("kind") == "StorageClass" and doc.get("allowVolumeExpansion") is True
    }


def grown_on_fixed_storage(
    base: dict[tuple[str, str], tuple[int, str | None]],
    head: dict[tuple[str, str], tuple[int, str | None]],
    expandable: set[str],
) -> list[str]:
    """比基準大、而 StorageClass 不在 `expandable` 的 Cluster。縮小另由 `shrunk` 報，這裡不重複。"""
    problems = []
    for (ns, name), (size, storage_class) in sorted(head.items()):
        if (ns, name) not in base or size <= base[(ns, name)][0]:
            continue
        if storage_class in expandable:
            continue
        label = storage_class or "（未指名，用叢集預設）"
        before = base[(ns, name)][0] / 2**30
        problems.append(
            f"{ns or '(no namespace)'}/{name}: {before:g}Gi → {size / 2**30:g}Gi（StorageClass {label} 不能擴容）"
        )
    return problems


def _build(root: Path, overlay: str) -> str:
    proc = subprocess.run(
        [os.environ.get("KUSTOMIZE", "kustomize"), "build", "--enable-helm", str(root / overlay)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"kustomize build {overlay} failed ({proc.returncode}): {proc.stderr.strip()[:500]}")
    return proc.stdout


LIVE = {
    "infrastructure/overlays/staging": ("default", "chepb-staging"),
    "infrastructure/overlays/prod": ("twcc-prod", "chepb"),
}


def live_sizes(context: str, namespace: str) -> dict[tuple[str, str], int]:
    proc = subprocess.run(
        ["kubectl", "--context", context, "-n", namespace, "get", "clusters.postgresql.cnpg.io", "-o", "yaml"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"kubectl --context {context} 讀 Cluster 失敗：{proc.stderr.strip()[:300]}")
    items = (yaml.safe_load(proc.stdout) or {}).get("items", [])
    return cluster_sizes("---\n".join(yaml.safe_dump(item) for item in items))


def _rev_exists(rev: str) -> bool:
    return (
        subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], capture_output=True).returncode
        == 0
    )


def resolve_base(explicit: str | None) -> str | None:
    """基準版本；CI 是淺 clone，缺就 fetch 一次。MR pipeline 以外沒有「變更」可比，回 None（呼叫端略過）。"""
    for candidate in (explicit, os.environ.get("CI_MERGE_REQUEST_DIFF_BASE_SHA"), "origin/main"):
        if not candidate:
            continue
        if not _rev_exists(candidate):
            subprocess.run(["git", "fetch", "--depth=1", "origin", candidate], capture_output=True)
        if _rev_exists(candidate):
            return candidate
    if os.environ.get("CI") and not os.environ.get("CI_MERGE_REQUEST_DIFF_BASE_SHA"):
        return None
    raise RuntimeError(
        "找不到可比對的基準版本（--base-ref、CI_MERGE_REQUEST_DIFF_BASE_SHA、origin/main 都不在）：跑不了的守門不算通過"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-ref", default=None)
    parser.add_argument("--live", action="store_true", help="也比對叢集現值（需要 kubectl 連得上兩區）")
    args = parser.parse_args(argv)
    try:
        base_ref = resolve_base(args.base_ref)
    except RuntimeError as exc:
        print(f"[check-cnpg-storage] ERROR: {exc}", file=sys.stderr)
        return 2
    if base_ref is None:
        print("[check-cnpg-storage] SKIP: 不是 merge-request pipeline，沒有「變更」可比對。")
        return 0
    root = Path(
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
        ).stdout.strip()
    )
    with tempfile.TemporaryDirectory() as tmp:
        archive = subprocess.run(["git", "archive", base_ref], cwd=root, capture_output=True, check=False)
        if archive.returncode != 0:
            print(
                f"[check-cnpg-storage] git archive {base_ref} failed: {archive.stderr.decode()[:300]}", file=sys.stderr
            )
            return 1
        subprocess.run(["tar", "-x", "-C", tmp], input=archive.stdout, check=True)
        problems: list[str] = []
        for overlay in OVERLAYS:
            if not (Path(tmp) / overlay).is_dir():
                print(f"[check-cnpg-storage] SKIP {overlay}: 基準版本 {base_ref} 沒有這個 overlay，無從比對。")
                continue
            try:
                head_render = _build(root, overlay)
                base_render = _build(Path(tmp), overlay)
                head = cluster_sizes(head_render)
                problems += [f"{overlay}: {line}" for line in shrunk(cluster_sizes(base_render), head)]
                # 基準樹與目前樹都宣告可擴才放行（交集），避免同一個 MR 翻旗標又放大。
                expandable = expandable_classes(base_render) & expandable_classes(head_render)
                problems += [
                    f"{overlay}: {line}"
                    for line in grown_on_fixed_storage(
                        cluster_storage(base_render), cluster_storage(head_render), expandable
                    )
                ]
                if args.live:
                    context, namespace = LIVE[overlay]
                    problems += [
                        f"{overlay}（叢集現值）: {line}" for line in shrunk(live_sizes(context, namespace), head)
                    ]
            except RuntimeError as exc:
                print(f"[check-cnpg-storage] ERROR: {exc}", file=sys.stderr)
                return 2 if args.live and "kubectl" in str(exc) else 1
    if problems:
        print(
            "[check-cnpg-storage] ERROR: CNPG storage.size 不得縮小（webhook 會拒絕，Argo sync 失敗），"
            "StorageClass 不能擴容時也不得放大（PVC 擴容被拒、operator reconcile 卡死，單實例 Postgres 停機）：",
            file=sys.stderr,
        )
        for line in problems:
            print(f"  - {line}", file=sys.stderr)
        return 1
    print(
        f"[check-cnpg-storage] OK: 兩區 Cluster storage.size 相對 {base_ref} 沒有縮小，"
        "也沒有在不能擴容的 StorageClass 上放大"
    )
    return 0


def _selftest() -> int:
    def cluster(size: str, name: str = "chepb-postgres", ns: str = "chepb-staging", storage_class: str | None = None) -> str:
        cls = f"    storageClass: {storage_class}\n" if storage_class else ""
        return (
            "apiVersion: postgresql.cnpg.io/v1\nkind: Cluster\n"
            f"metadata:\n  name: {name}\n  namespace: {ns}\nspec:\n  storage:\n    size: {size}\n{cls}"
        )

    def storage_class(name: str, expandable: bool | None) -> str:
        flag = "" if expandable is None else f"allowVolumeExpansion: {str(expandable).lower()}\n"
        return (
            f"apiVersion: storage.k8s.io/v1\nkind: StorageClass\nmetadata:\n  name: {name}\n"
            f"provisioner: rancher.io/local-path\n{flag}"
        )

    sizes = cluster_sizes
    # 縮小要抓到（2026-10-29 事故：叢集已記下 15Gi，overlay 被改回 10Gi）；持平／變大不誤報
    assert shrunk(sizes(cluster("15Gi")), sizes(cluster("10Gi"))) == ["chepb-staging/chepb-postgres: 15Gi → 10Gi"]
    assert shrunk(sizes(cluster("10Gi")), sizes(cluster("10Gi"))) == []
    assert shrunk(sizes(cluster("10Gi")), sizes(cluster("15Gi"))) == []
    # 單位先換算再比
    assert to_bytes("1Ti") > to_bytes("1000Gi")
    assert shrunk(sizes(cluster("1Ti")), sizes(cluster("1000Gi")))
    assert not shrunk(sizes(cluster("1024Gi")), sizes(cluster("1Ti")))
    # 新 Cluster、被移除的 Cluster、其他 kind 都不算縮小
    other = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: x\n"
    assert shrunk(sizes(other), sizes(cluster("1Gi", name="brand-new") + "---\n" + other)) == []
    assert shrunk(sizes(cluster("1Gi")), {}) == []
    # 同名不同 namespace 不混淆
    two = lambda a, b: sizes(cluster(a, ns="chepb") + "---\n" + cluster(b, ns="chepb-staging"))  # noqa: E731
    assert shrunk(two("20Gi", "10Gi"), two("20Gi", "15Gi")) == []

    # 另一半：不能擴容的 StorageClass 上連放大都不准（PVC 擴容被拒、operator reconcile 卡死）
    stor = cluster_storage
    base, head = stor(cluster("10Gi", storage_class="chepb-ssd")), stor(cluster("15Gi", storage_class="chepb-ssd"))
    fixed = expandable_classes(storage_class("chepb-ssd", False))
    assert grown_on_fixed_storage(base, head, fixed) == [
        "chepb-staging/chepb-postgres: 10Gi → 15Gi（StorageClass chepb-ssd 不能擴容）"
    ]
    ok = expandable_classes(storage_class("chepb-ssd", True))
    assert ok == {"chepb-ssd"} and grown_on_fixed_storage(base, head, ok) == []
    # 同一個變更一邊翻旗標一邊放大：main() 取基準與目前的交集，所以仍被擋
    assert grown_on_fixed_storage(base, head, fixed & ok)
    # 沒寫 allowVolumeExpansion＝預設 false；class 不在渲染結果、沒指名 class 都證明不了可擴，保守擋
    assert expandable_classes(storage_class("plain", None)) == set()
    assert len(grown_on_fixed_storage(stor(cluster("10Gi", storage_class="x")), stor(cluster("15Gi", storage_class="x")), set())) == 1
    assert len(grown_on_fixed_storage(stor(cluster("10Gi")), stor(cluster("15Gi")), set())) == 1
    # 持平、縮小（由 shrunk 報，不重複）、新 Cluster 都不算放大
    same = stor(cluster("15Gi", storage_class="chepb-ssd"))
    assert grown_on_fixed_storage(same, same, fixed) == []
    assert grown_on_fixed_storage(same, stor(cluster("10Gi", storage_class="chepb-ssd")), fixed) == []
    assert grown_on_fixed_storage({}, stor(cluster("50Gi", storage_class="chepb-ssd")), set()) == []

    # --live：讀叢集現值；讀不到要大聲失敗
    listing = "apiVersion: v1\nkind: List\nitems:\n" + "".join(
        ("- " if i == 0 else "  ") + line + "\n" for i, line in enumerate(cluster("15Gi").splitlines())
    )
    real_run = subprocess.run
    try:
        subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=listing, stderr="")  # type: ignore[assignment]
        live = live_sizes("default", "chepb-staging")
        assert live == {("chepb-staging", "chepb-postgres"): 15 * 2**30}
        assert shrunk(live, sizes(cluster("10Gi"))) == ["chepb-staging/chepb-postgres: 15Gi → 10Gi"]
        subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="no route")  # type: ignore[assignment]
        try:
            live_sizes("twcc-prod", "chepb")
        except RuntimeError as exc:
            assert "kubectl" in str(exc)
        else:
            raise AssertionError("kubectl 連不上必須 raise，不能當成沒有 Cluster")
    finally:
        subprocess.run = real_run  # type: ignore[assignment]
    print("check-cnpg-storage-never-shrinks selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
