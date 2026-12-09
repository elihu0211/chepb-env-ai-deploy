#!/usr/bin/env python3
"""
check-prod-pvc-capacity.py

Prod (TWCC) PVC 宣告總量 vs 實體資料碟。

2026-09-29 正式區因 /data（/dev/vdb）磁碟壓力驅逐 pod。該碟實體約 195.8GiB，
但全叢集 PVC 宣告加總 237GiB（超賣約 121%）：StorageClass 是 rancher.io/local-path，
完全不強制容量，宣告值只是帳面數字，每個 PVC 都可以寫爆共用的同一顆碟。

本守門從 git 推導「正式區宣告了多少 PVC」，跟 capacity profile 的資料碟比：

  推導 ≤ dataDisk.declaredPvcCeiling      超過即 fail（不准繼續擴大超賣）
  declaredPvcCeiling ≥ dataDisk.size      ceiling 是債務標記，不是低於實體的容量目標
  推導 > dataDisk.size                    印 WARNING（既有債務，不 fail）

ceiling 只能在同一支 PR 內被明文提高，且要在 PR 描述說明為什麼。它凍結的是「現況」，
不是「可接受的量」；讓總量回到實體以下需要縮容或搬遷（local-path 無法原地縮 PVC）。

推導來源（只認 git 內明寫的值；不猜 chart 預設值）：
  1. 正式區 apps／infrastructure overlay render：PersistentVolumeClaim、
     StatefulSet.volumeClaimTemplates × replicas、CNPG Cluster storage(+walStorage) × instances
  2. prod 叢集 ArgoCD Application 的 helm.valuesObject 明寫的持久化容量
     （kube-prometheus-stack、loki-stack、langfuse-prod-helm）；這些 Application 的
     本地 path source（例如 langfuse-prod 的 CNPG Cluster）一併 render

推導不到的（輸出會逐條註明）：chart 預設值不在 git 的 PVC，以及已存在於叢集內、
不在 git 的孤兒 PVC（例如 langfuse-prod 的 ZooKeeper 3×8Gi，chart 早已
zookeeper.enabled=false，PVC 是舊殘留）——所以本守門的推導值是叢集實況的下限。

資料碟大小描述這台機器，與 allocatable 同屬手填欄位，SSOT：
capacity/twcc-prod.yaml

Usage:
  python3 ci/scripts/check-prod-pvc-capacity.py
  python3 ci/scripts/check-prod-pvc-capacity.py --selftest
"""
from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import yaml

SCRIPT_NAME = "check-prod-pvc-capacity"
PROFILE = Path("capacity/twcc-prod.yaml")
OVERLAYS = (
    Path("apps/overlays/prod"),
    Path("infrastructure/overlays/prod"),
)
# prod 叢集實際部署哪些 Application 是這個 overlay 的 patch 結果（刪掉 staging 專屬那幾個），
# 直接 render 它，不自己維護「正式區有哪幾份 application-*.yaml」的清單。
ARGO_OVERLAY = Path("clusters/prod")


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


sys.path.insert(0, str(Path(__file__).parent))
from _capacity_manifest_lib import fmt_gi, load_docs, parse_mem  # noqa: E402

# (位元組, 說明)
Row = tuple[int, str]


def kustomize_build(repo: Path, path: Path) -> str:
    kustomize = os.environ.get("KUSTOMIZE", "kustomize")
    proc = subprocess.run(
        [kustomize, "build", "--enable-helm", str(path)],
        check=False, capture_output=True, text=True, cwd=str(repo),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"kustomize build {path} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout


def dig(obj: object, dotted: str) -> object | None:
    """沿著 a.b.c 取值；任一層不是 dict 或不存在就回 None。"""
    for key in dotted.split("."):
        if not isinstance(obj, dict) or key not in obj:
            return None
        obj = obj[key]
    return obj


def _name(d: dict) -> str:
    md = d.get("metadata") or {}
    ns = md.get("namespace")
    return f"{ns}/{md.get('name')}" if ns else str(md.get("name"))


def manifest_pvcs(docs: list[dict]) -> list[Row]:
    """render 後的 manifest 直接宣告的 PVC。"""
    rows: list[Row] = []
    for d in docs:
        kind = d.get("kind")
        spec = d.get("spec") or {}
        if kind == "PersistentVolumeClaim":
            size = dig(spec, "resources.requests.storage")
            if size is not None:
                rows.append((parse_mem(size), f"PersistentVolumeClaim/{_name(d)}"))
        elif kind == "StatefulSet":
            replicas = int(spec.get("replicas") if spec.get("replicas") is not None else 1)
            for vct in spec.get("volumeClaimTemplates") or []:
                size = dig(vct.get("spec"), "resources.requests.storage")
                if size is None:
                    continue
                vname = (vct.get("metadata") or {}).get("name")
                rows.append((
                    replicas * parse_mem(size),
                    f"StatefulSet/{_name(d)} volumeClaimTemplate {vname} ×{replicas}",
                ))
        elif kind == "Cluster" and str(d.get("apiVersion", "")).startswith("postgresql.cnpg.io/"):
            instances = int(spec.get("instances") if spec.get("instances") is not None else 1)
            for field in ("storage", "walStorage"):
                size = dig(spec, f"{field}.size")
                if size is not None:
                    rows.append((
                        instances * parse_mem(size),
                        f"CNPG Cluster/{_name(d)} {field} ×{instances}",
                    ))
    return rows


def _values(app: dict) -> dict:
    """Application 所有 source 的 helm.valuesObject（合併；同名鍵後者蓋前者）。"""
    spec = app.get("spec") or {}
    out: dict = {}
    for src in spec.get("sources") or [spec.get("source") or {}]:
        vo = dig(src, "helm.valuesObject")
        if isinstance(vo, dict):
            out.update(vo)
    return out


def _count(v: dict, path: str) -> int:
    n = dig(v, path)
    return 1 if n is None else int(n)


def prometheus_stack_pvcs(v: dict) -> tuple[list[Row], list[str]]:
    rows: list[Row] = []
    # prometheus 用 storageSpec、alertmanager 用 storage，chart 兩邊命名不同
    for label, base, key in (
        ("prometheus", "prometheus.prometheusSpec", "storageSpec"),
        ("alertmanager", "alertmanager.alertmanagerSpec", "storage"),
    ):
        size = dig(v, f"{base}.{key}.volumeClaimTemplate.spec.resources.requests.storage")
        if size is not None:
            # chart 的 replicas 預設為 1；這裡只在明寫時放大
            n = _count(v, f"{base}.replicas")
            rows.append((n * parse_mem(size), f"kube-prometheus-stack {label} volumeClaimTemplate ×{n}"))
    return rows, []


def loki_pvcs(v: dict) -> tuple[list[Row], list[str]]:
    size = dig(v, "singleBinary.persistence.size")
    if size is None:
        return [], []
    n = _count(v, "singleBinary.replicas")
    return [(n * parse_mem(size), f"loki-stack singleBinary.persistence ×{n}")], []


def langfuse_pvcs(v: dict) -> tuple[list[Row], list[str]]:
    """Langfuse chart 的 ClickHouse、Valkey 有部署時才從 values 推導；
    `deploy: false` 時它們是本地目錄的 StatefulSet（apps/base/langfuse，D31），由 manifest_pvcs 計入。"""
    rows: list[Row] = []
    notes: list[str] = []
    if dig(v, "clickhouse.deploy") is not False:
        size = dig(v, "clickhouse.persistence.size")
        shards, reps = dig(v, "clickhouse.shards"), dig(v, "clickhouse.replicaCount")
        if size is None or shards is None or reps is None:
            notes.append("langfuse clickhouse：persistence.size／shards／replicaCount 未全部明寫，chart 預設值不在 git，無法推導")
        else:
            n = int(shards) * int(reps)
            rows.append((n * parse_mem(size), f"langfuse clickhouse persistence ×{n}"))
        if dig(v, "clickhouse.zookeeper.enabled") is not False:
            notes.append("langfuse clickhouse.zookeeper.enabled 未明寫 false：ZooKeeper PVC 數量與大小是 chart 預設值，無法推導")
    if dig(v, "redis.deploy") and dig(v, "redis.primary.persistence.size") is None:
        notes.append("langfuse redis：未明寫 primary.persistence.size，chart 預設值不在 git，無法推導")
    return rows, notes


# Application 名稱 → 萃取函式。只認路徑被明寫的值，新增持久化元件時在這裡加一行。
HELM_EXTRACTORS = {
    "kube-prometheus-stack": prometheus_stack_pvcs,
    "loki-stack": loki_pvcs,
    "langfuse-prod-helm": langfuse_pvcs,
}


def helm_pvcs(apps: list[dict]) -> tuple[list[Row], list[str]]:
    rows: list[Row] = []
    notes: list[str] = []
    for app in apps:
        extract = HELM_EXTRACTORS.get((app.get("metadata") or {}).get("name"))
        if extract:
            r, n = extract(_values(app))
            rows += r
            notes += n
    return rows, notes


def local_sources(apps: list[dict]) -> list[Path]:
    """萃取對象 Application 內、指向本 repo 目錄的 source（例如 langfuse-prod 的 CNPG Cluster）。"""
    paths: list[Path] = []
    for app in apps:
        if (app.get("metadata") or {}).get("name") not in HELM_EXTRACTORS:
            continue
        spec = app.get("spec") or {}
        for src in spec.get("sources") or [spec.get("source") or {}]:
            if src.get("path") and not src.get("chart"):
                paths.append(Path(src["path"]))
    return paths


def load_data_disk(profile: dict) -> tuple[int, int]:
    disk = (profile.get("spec") or {}).get("dataDisk") or {}
    try:
        return parse_mem(disk["size"]), parse_mem(disk["declaredPvcCeiling"])
    except KeyError as exc:
        raise ValueError(f"{PROFILE} 缺少 spec.dataDisk.{exc.args[0]}") from exc


def evaluate(rows: list[Row], notes: list[str], disk: int, ceiling: int) -> int:
    total = sum(b for b, _ in rows)
    info(f"正式區 git 可推導的 PVC 宣告（共 {len(rows)} 項，由大到小）：")
    for b, label in sorted(rows, reverse=True):
        info(f"  {fmt_gi(b):>9}  {label}")
    info(f"合計 {fmt_gi(total)}；資料碟 {fmt_gi(disk)}；debt ceiling {fmt_gi(ceiling)}")
    for n in notes:
        info(f"未計入：{n}")
    info("未計入：叢集內、不在 git 的孤兒 PVC（例如 langfuse-prod 的 ZooKeeper 3×8Gi，以及 D31 切換後保留的舊 ClickHouse、Valkey PVC）")

    rc = 0
    if ceiling < disk:
        error(
            f"declaredPvcCeiling={fmt_gi(ceiling)} < dataDisk.size={fmt_gi(disk)}："
            "ceiling 是超賣的債務標記，低於實體碟沒有意義（那是容量目標）。"
        )
        rc = 1
    if total > ceiling:
        error(
            f"正式區 PVC 宣告總量 {fmt_gi(total)} 超過 declaredPvcCeiling {fmt_gi(ceiling)}"
            f"（+{fmt_gi(total - ceiling)}）。local-path 不強制容量，宣告越多，共用的 /data 越容易被寫滿而驅逐 pod。"
            "先縮小或移除 PVC；確實要擴大，就在同一支 PR 提高 ceiling 並於 PR 描述說明理由。"
            f"每項貢獻見上方清單（{PROFILE}）。"
        )
        rc = 1
    if total > disk:
        info(
            f"WARNING: 推導的宣告總量 {fmt_gi(total)} 已超過實體資料碟 {fmt_gi(disk)}"
            f"（{total / disk:.0%}）。這是既有債務：ceiling 只凍結現況、不准繼續擴大，"
            "要回到實體以下需縮容或搬遷，且 git 推導值還不含叢集內的孤兒 PVC。"
        )
    floor = max(total, disk)
    if rc == 0 and ceiling > floor:
        info(f"NOTE: 債務已下降，declaredPvcCeiling 可同步調降到 {fmt_gi(floor)}")
    if rc == 0:
        info("OK: PVC 宣告總量未超過 declaredPvcCeiling")
    return rc


_SELFTEST_DOCS = """
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: scratch, namespace: ns}
spec: {resources: {requests: {storage: 3Gi}}}
---
apiVersion: apps/v1
kind: StatefulSet
metadata: {name: zk, namespace: ns}
spec:
  replicas: 3
  volumeClaimTemplates:
    - metadata: {name: data}
      spec: {resources: {requests: {storage: 8Gi}}}
---
apiVersion: apps/v1
kind: StatefulSet
metadata: {name: default-replica, namespace: ns}
spec:
  volumeClaimTemplates:
    - metadata: {name: data}
      spec: {resources: {requests: {storage: 1Gi}}}
---
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata: {name: pg, namespace: ns}
spec:
  instances: 2
  storage: {size: 5Gi}
  walStorage: {size: 1Gi}
---
apiVersion: example.io/v1
kind: Cluster
metadata: {name: not-cnpg, namespace: ns}
spec: {instances: 9, storage: {size: 100Gi}}
"""

_SELFTEST_APPS = """
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata: {name: kube-prometheus-stack}
spec:
  sources:
    - {path: x}
    - chart: kube-prometheus-stack
      helm:
        valuesObject:
          prometheus:
            prometheusSpec:
              storageSpec:
                volumeClaimTemplate: {spec: {resources: {requests: {storage: 10Gi}}}}
          alertmanager:
            alertmanagerSpec:
              replicas: 2
              storage:
                volumeClaimTemplate: {spec: {resources: {requests: {storage: 5Gi}}}}
---
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata: {name: loki-stack}
spec:
  source:
    helm:
      valuesObject:
        singleBinary: {replicas: 1, persistence: {size: 20Gi}}
---
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata: {name: langfuse-prod-helm}
spec:
  sources:
    - {path: apps/overlays/prod/langfuse}
    - chart: langfuse
      helm:
        valuesObject:
          clickhouse:
            shards: 1
            replicaCount: 1
            persistence: {size: 50Gi}
            zookeeper: {enabled: false}
          redis: {deploy: true}
---
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata: {name: unrelated}
spec:
  source:
    helm:
      valuesObject:
        singleBinary: {persistence: {size: 999Gi}}
"""

_GI = 1024**3


def selftest() -> int:
    rows = manifest_pvcs(load_docs(_SELFTEST_DOCS))
    got = sorted(b // _GI for b, _ in rows)
    # PVC 3 + zk 3×8 + default-replica 1 + CNPG 2×5 + 2×1 wal；非 CNPG 的 Cluster 不計
    if got != [1, 2, 3, 10, 24]:
        error(f"selftest: manifest PVC 推導錯誤 {got}")
        return 1
    apps = load_docs(_SELFTEST_APPS)
    hrows, notes = helm_pvcs(apps)
    got = sorted(b // _GI for b, _ in hrows)
    # prometheus 10 + alertmanager 2×5 + loki 20 + clickhouse 50；unrelated 不計
    if got != [10, 10, 20, 50]:
        error(f"selftest: helm valuesObject 萃取錯誤 {got}")
        return 1
    if len(notes) != 1 or "redis" not in notes[0]:
        error(f"selftest: redis 未明寫大小應只註明無法推導，得到 {notes}")
        return 1
    # kube-prometheus-stack 的 {path: x} 與 langfuse 的本地目錄都取；chart source 與 unrelated 不取
    if local_sources(apps) != [Path("x"), Path("apps/overlays/prod/langfuse")]:
        error("selftest: 應只取萃取對象 Application 的本地 path source")
        return 1
    zk_on = langfuse_pvcs({"clickhouse": {"shards": 1, "replicaCount": 1, "persistence": {"size": "1Gi"}}})
    if not any("zookeeper" in n for n in zk_on[1]):
        error("selftest: zookeeper.enabled 未明寫 false 必須註明無法推導")
        return 1
    partial = langfuse_pvcs({"clickhouse": {"persistence": {"size": "50Gi"}, "zookeeper": {"enabled": False}}})
    if partial[0]:
        error("selftest: shards／replicaCount 沒明寫時不可猜預設值")
        return 1
    # D31：chart 不再部署 ClickHouse／Valkey 時，values 沒有大小也不該被當成「無法推導」
    external = langfuse_pvcs({"clickhouse": {"deploy": False, "host": "x"}, "redis": {"deploy": False, "host": "y"}})
    if external != ([], []):
        error(f"selftest: deploy:false 時不該有 PVC 或註記，得到 {external}")
        return 1

    def run(total_gi: int, disk_gi: int, ceiling_gi: int) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):  # 預期失敗的 error() 不噴到終端
            rc = evaluate([(total_gi * _GI, "x")], [], disk_gi * _GI, ceiling_gi * _GI)
        return rc, buf.getvalue()

    if run(205, 195, 205)[0] != 0:
        error("selftest: 總量等於 ceiling 必須通過")
        return 1
    if run(206, 195, 205)[0] != 1:
        error("selftest: 總量超過 ceiling 必須失敗")
        return 1
    if run(100, 195, 190)[0] != 1:
        error("selftest: ceiling 低於資料碟必須失敗")
        return 1
    if "WARNING" not in run(205, 195, 205)[1]:
        error("selftest: 總量超過資料碟必須印 WARNING")
        return 1
    if "WARNING" in run(100, 195, 195)[1]:
        error("selftest: 總量未超過資料碟不該印 WARNING")
        return 1
    if "可同步調降" not in run(150, 195, 205)[1]:
        error("selftest: ceiling 高於 max(總量, 資料碟) 應提示可調降")
        return 1
    if load_data_disk({"spec": {"dataDisk": {"size": "195Gi", "declaredPvcCeiling": "205Gi"}}}) != (195 * _GI, 205 * _GI):
        error("selftest: dataDisk 解析錯誤")
        return 1
    try:
        load_data_disk({"spec": {}})
    except ValueError:
        pass
    else:
        error("selftest: 缺 dataDisk 欄位必須報錯")
        return 1
    info("selftest OK")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo-root", type=Path, default=Path("."))
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args(argv)
    if args.selftest:
        return selftest()
    repo = args.repo_root.resolve()
    try:
        profile = yaml.safe_load((repo / PROFILE).read_text())
        if not profile or profile.get("kind") != "ClusterCapacityProfile":
            raise ValueError(f"{PROFILE} must be kind ClusterCapacityProfile")
        disk, ceiling = load_data_disk(profile)
        info(f"rendering {', '.join(map(str, OVERLAYS))}, {ARGO_OVERLAY} …")
        docs = load_docs("\n---\n".join(kustomize_build(repo, o) for o in OVERLAYS))
        apps = [
            d for d in load_docs(kustomize_build(repo, ARGO_OVERLAY)) if d.get("kind") == "Application"
        ]
        for path in local_sources(apps):
            docs += load_docs(kustomize_build(repo, path))
        hrows, notes = helm_pvcs(apps)
        return evaluate(manifest_pvcs(docs) + hrows, notes, disk, ceiling)
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
