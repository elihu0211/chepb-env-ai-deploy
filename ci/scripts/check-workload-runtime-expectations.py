#!/usr/bin/env python3
"""
check-workload-runtime-expectations.py

八條「清單必須這樣寫，否則執行期默默壞掉」的部署側期望（原本是程式碼庫的 pytest，守的卻是清單，
屬部署側責任）。驗的都是渲染結果，不讀應用原始碼。

1. **探針 CronJob 的 deadline**（staging `chepb-probe-structured-output-window`）：最後一發可能在 duration
   結束前一刻才開打並吃滿單發逾時，所以 activeDeadlineSeconds 要容得下
   `--duration` ＋ `--per-sample-timeout` ＋ 30 秒啟動與收尾；且嚴格小於排程間隔
   （concurrencyPolicy: Forbid 之下，deadline 不小於間隔就會跳過下一輪）。
   duration 與單發逾時必須在 args 明寫——部署側不靠 CLI 預設值，預設值改了清單不會跟著動。
   間隔從 schedule 的 `*/N` 推導，不另寫一份常數。
2. **兩區 data-init CronJob 判空只用 `chepb.cli.legal_corpus_count`**：法規正文在 PostgreSQL，
   判空呼叫別的東西（或沒呼叫）會讓「法規為空才重灌」的判斷失效：誤判為空會全量重灌，誤判非空則空庫永遠不重建。
3. **每個 parse-worker Deployment 必須帶 `valkey-cache-access: "true"`**：視覺轉寫與向量快取打 chepb-valkey-cache，
   default-deny NetworkPolicy 認這個標籤；少了它，每次快取查詢都要等到連線逾時。
4. **parse-worker 三個通道各一個 Deployment，各自明寫 `KB_PARSE_WORKER_LANE`**：一個行程只服務一條通道，鍵在程式裡
   沒有預設值；少一個通道就沒人領那個佇列，兩個 Deployment 指到同一條通道就重複領、記憶體疊加（2026-11-04 OOMKilled）。
5. **兩區 SeaweedFS 的 startup／readiness 探針必須打 S3 gateway**：同一個行程是 master、volume、filer 與 S3，
   客戶端（backend、Langfuse、etcd 快照備份）只打 S3；探針若只看 master（9333），S3 listener 起不來或掛了
   pod 照樣 Ready。S3 port 從同一份渲染結果的 entrypoint.sh（`-s3.port=`）推導，不另寫一份常數；路徑限
   S3 gateway 的免簽章健康路由（根路徑 `/` 要簽章，會回 403）。
6. **兩區 `chepb-housekeeping-daily` 必須接得到 Langfuse**：它清除到期的 👎 候選案例（存在 Langfuse 的個資），
   缺連線設定時該步驟記 `skipped`、結束碼 0，排程照樣成功，只是永遠不清。連線 env 與 chepb-backend
   逐項相同；放行 chepb-backend 到 Langfuse 的 egress 與 Langfuse 側 ingress 也要放行它（port 與目標從
   放行 backend 的那幾條規則推導，不另寫常數）。
7. **兩區 `chepb-sync-admin-nightly` 的記憶體上限必須大於同一批資料的補空窗排程**：它以子行程跑同樣的解析，
   外面還常駐一個 cron_runner 行程，兩者算在同一個容器。來源沒有新版時不會解析，上限寫小了平常照樣成功，
   直到來源發布新版那天才 OOMKilled，之後每天失敗（2026-12-24 兩區門牌同步）。
8. **兩區應用層的每個 pod 範本 `ndots` 不大於 2**：預設 5 會讓 `<服務>.<ns>.svc.cluster.local`（四個點）與外部主機名稱
   先逐一補上 search 網域去查，而 search 清單會繼承節點主機的網域，那幾次查詢要出叢集、有時超過兩秒。名稱最後仍解得出來，
   所以清單檢查與健康探針都看不到，只有逾時較短的呼叫會失敗（正式區的 Langfuse 評分漏記，docs/decisions.md D42）。

Usage:
  python3 ci/scripts/check-workload-runtime-expectations.py
  python3 ci/scripts/check-workload-runtime-expectations.py --selftest
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from _capacity_manifest_lib import parse_mem
from _np_manifest_lib import kustomize_build, labels_match_selector, pod_template

SCRIPT_NAME = "check-workload-runtime-expectations"
STAGING = "apps/overlays/staging"
PROD = "apps/overlays/prod"
PROBE = "chepb-probe-structured-output-window"
PROBE_OVERHEAD_S = 30
DATA_INIT = {STAGING: "staging-data-init", PROD: "prod-data-init"}
LEGAL_COUNT_CLI = "chepb.cli.legal_corpus_count"
# Deployment 名稱 → 它必須服務的通道（apps/base/parse-worker/{general,oversize,vision}）。
PARSE_WORKERS = {
    "chepb-parse-worker": "general",
    "chepb-parse-worker-oversize": "oversize",
    "chepb-parse-worker-vision": "vision",
}
LANE_ENV = "KB_PARSE_WORKER_LANE"
# infra overlay → 該區 SeaweedFS StatefulSet 名稱（staging 有自己的 overlay statefulset，prod 直接吃 base）。
INFRA_STAGING = "infrastructure/overlays/staging"
INFRA_PROD = "infrastructure/overlays/prod"
SEAWEEDFS = {INFRA_STAGING: "staging-seaweedfs", INFRA_PROD: "chepb-seaweedfs"}
# S3 gateway 的免簽章健康路由（weed/s3api/s3api_server.go，皆由 StatusHandler 回 200）。
S3_HEALTH_PATHS = ("/healthz", "/readyz", "/status")
S3_PORT_RE = re.compile(r"-s3\.port=(\d+)")
# app overlay → 同區 Langfuse overlay（NetworkPolicy 的 ingress 端在那裡）。
LANGFUSE = {STAGING: "apps/overlays/staging/langfuse", PROD: "apps/overlays/prod/langfuse"}
HOUSEKEEPING = "chepb-housekeeping-daily"
LANGFUSE_ENV = ("OTEL_EXPORTER_OTLP_ENDPOINT", "LANGFUSE_OTLP_AUTH_HEADER")
ADMIN_NIGHTLY = "chepb-sync-admin-nightly"
# 只在從未載入過時跑同一套解析的補空窗排程。
ADMIN_BOOTSTRAPS = ("chepb-bootstrap-admin-reference", "chepb-bootstrap-door-plates")
# 2 讓 `<服務>.<ns>`（一個點）仍走 search 清單，兩個點以上的名稱先照原樣查。
MAX_NDOTS = 2


def _find(docs: list[dict[str, Any]], kind: str, name: str) -> dict[str, Any] | None:
    return next((d for d in docs if d.get("kind") == kind and (d.get("metadata") or {}).get("name") == name), None)


def _flag(args: list[str], name: str) -> float | None:
    """`--name value` 或 `--name=value` 的數值；沒寫回傳 None。"""
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return float(args[i + 1])
        if a.startswith(name + "="):
            return float(a.split("=", 1)[1])
    return None


def probe_violations(docs: list[dict[str, Any]]) -> list[str]:
    cj = _find(docs, "CronJob", PROBE)
    if cj is None:
        return [f"渲染結果沒有 CronJob {PROBE}"]
    job = cj["spec"]["jobTemplate"]["spec"]
    containers = job["template"]["spec"].get("containers") or []
    args = [str(a) for c in containers for a in (c.get("args") or [])]
    errs: list[str] = []
    duration, sample = _flag(args, "--duration"), _flag(args, "--per-sample-timeout")
    for flag, value in (("--duration", duration), ("--per-sample-timeout", sample)):
        if value is None:
            errs.append(f"{PROBE} 的 args 沒有明寫 {flag}（部署側不靠 CLI 預設值推算 deadline）")
    deadline = job.get("activeDeadlineSeconds")
    if deadline is None:
        errs.append(f"{PROBE} 沒有 activeDeadlineSeconds")
    m = re.fullmatch(r"\*/(\d+) \* \* \* \*", str(cj["spec"].get("schedule", "")))
    if m is None:
        errs.append(f"{PROBE} 的 schedule {cj['spec'].get('schedule')!r} 不是 `*/N * * * *`，無法推導排程間隔")
    if errs:
        return errs
    interval = int(m.group(1)) * 60
    need = duration + sample + PROBE_OVERHEAD_S
    if need > deadline:
        errs.append(
            f"{PROBE} 的 activeDeadlineSeconds={deadline} 容不下 duration {duration:g} + 單發逾時 {sample:g} + "
            f"啟動收尾 {PROBE_OVERHEAD_S} = {need:g}（最壞的最後一發會被 deadline 砍掉）"
        )
    if deadline >= interval:
        errs.append(f"{PROBE} 的 activeDeadlineSeconds={deadline} 必須小於排程間隔 {interval}s（Forbid 之下才不會疊輪／跳輪）")
    return errs


def data_init_violations(docs: list[dict[str, Any]], name: str) -> list[str]:
    cj = _find(docs, "CronJob", name)
    if cj is None:
        return [f"渲染結果沒有 CronJob {name}"]
    containers = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"].get("containers") or []
    text = "\n".join(str(x) for c in containers for x in [*(c.get("command") or []), *(c.get("args") or [])])
    if f"python -m {LEGAL_COUNT_CLI}" not in text:
        return [f"{name} 沒有呼叫 `python -m {LEGAL_COUNT_CLI}`（法規為空的判斷失效）"]
    return []


def parse_worker_violations(docs: list[dict[str, Any]]) -> list[str]:
    errs: list[str] = []
    for name, lane in PARSE_WORKERS.items():
        dep = _find(docs, "Deployment", name)
        if dep is None:
            errs.append(f"渲染結果沒有 Deployment {name}")
            continue
        pod = dep["spec"]["template"]
        labels = ((pod.get("metadata") or {}).get("labels")) or {}
        if labels.get("valkey-cache-access") != "true":
            errs.append(f'{name} 的 pod 標籤缺 valkey-cache-access: "true"（default-deny 下每次快取查詢等到連線逾時）')
        containers = (pod.get("spec") or {}).get("containers") or []
        got = {e.get("name"): e.get("value") for c in containers for e in c.get("env") or []}.get(LANE_ENV)
        if got != lane:
            errs.append(f"{name} 的 {LANE_ENV} 是 {got!r}，應明寫 {lane!r}（鍵沒有預設通道，通道要一個一個 Deployment 對應）")
    return errs


def seaweedfs_probe_violations(docs: list[dict[str, Any]], name: str) -> list[str]:
    sts = _find(docs, "StatefulSet", name)
    if sts is None:
        return [f"渲染結果沒有 StatefulSet {name}"]
    pod = sts["spec"]["template"]["spec"]
    container = next((c for c in pod.get("containers") or [] if c.get("name") == "seaweedfs"), None)
    if container is None:
        return [f"{name} 沒有名為 seaweedfs 的容器"]
    cm_name = next(
        ((v.get("configMap") or {}).get("name") for v in pod.get("volumes") or [] if v.get("name") == "config"),
        None,
    )
    cm = _find(docs, "ConfigMap", cm_name) if cm_name else None
    match = S3_PORT_RE.search(((cm or {}).get("data") or {}).get("entrypoint.sh", ""))
    if match is None:
        return [f"{name} 的 entrypoint.sh 找不到 `-s3.port=`，推導不出 S3 port（探針要打的目標）"]
    s3_port = int(match.group(1))
    errs: list[str] = []
    for probe in ("startupProbe", "readinessProbe"):
        http = (container.get(probe) or {}).get("httpGet")
        if http is None:
            errs.append(f"{name} 的 {probe} 不是 httpGet（要打 S3 gateway :{s3_port}）")
            continue
        if http.get("port") != s3_port:
            errs.append(
                f"{name} 的 {probe} 打 port {http.get('port')!r}，應為 S3 port {s3_port}"
                "（只看 master 時 S3 掛了 pod 照樣 Ready）"
            )
        if http.get("path") not in S3_HEALTH_PATHS:
            errs.append(f"{name} 的 {probe} 路徑 {http.get('path')!r} 不是 S3 免簽章健康路由 {S3_HEALTH_PATHS}（根路徑要簽章會回 403）")
    return errs


def _env(pod: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {e["name"]: e for c in pod["spec"].get("containers") or [] for e in c.get("env") or []}


def housekeeping_langfuse_violations(app: list[dict[str, Any]], langfuse: list[dict[str, Any]]) -> list[str]:
    backend, job = _find(app, "Deployment", "chepb-backend"), _find(app, "CronJob", HOUSEKEEPING)
    if backend is None or job is None:
        return [f"渲染結果沒有 Deployment chepb-backend 或 CronJob {HOUSEKEEPING}"]
    backend_pod, job_pod = pod_template(backend), pod_template(job)
    backend_labels, job_labels = backend_pod["metadata"]["labels"], job_pod["metadata"]["labels"]
    errs: list[str] = []

    want, got = _env(backend_pod), _env(job_pod)
    for name in LANGFUSE_ENV:
        if name not in want:
            errs.append(f"chepb-backend 沒有 {name}，推導不出 {HOUSEKEEPING} 應有的值")
        elif got.get(name) != want[name]:
            errs.append(f"{HOUSEKEEPING} 的 {name} 缺少或與 chepb-backend 不同（👎 候選案例的到期清除會默默略過）")

    # egress：app overlay 裡放行 backend 往別的 namespace、且那個 namespace 是 Langfuse 的規則。
    namespaces = {d["metadata"].get("namespace") for d in langfuse if d.get("kind") == "NetworkPolicy"}
    egress = [
        np["spec"]["podSelector"]
        for np in app
        if np.get("kind") == "NetworkPolicy"
        and labels_match_selector(backend_labels, np["spec"].get("podSelector") or {})
        and any(
            ((to.get("namespaceSelector") or {}).get("matchLabels") or {}).get("kubernetes.io/metadata.name")
            in namespaces
            for rule in np["spec"].get("egress") or []
            for to in rule.get("to") or []
        )
    ]
    if not egress:
        errs.append("找不到放行 chepb-backend 到 Langfuse 的 egress NetworkPolicy")
    elif not any(labels_match_selector(job_labels, sel) for sel in egress):
        errs.append(f"{HOUSEKEEPING} 沒有往 Langfuse 的 egress NetworkPolicy（default-deny 下清除會連線逾時）")

    # ingress：Langfuse 側放行本區 backend 的 from 項目。
    app_ns = backend["metadata"].get("namespace")
    sources = [
        src.get("podSelector") or {}
        for np in langfuse
        if np.get("kind") == "NetworkPolicy"
        for rule in np["spec"].get("ingress") or []
        for src in rule.get("from") or []
        if ((src.get("namespaceSelector") or {}).get("matchLabels") or {}).get("kubernetes.io/metadata.name") == app_ns
        and labels_match_selector(backend_labels, src.get("podSelector") or {})
    ]
    if not sources:
        errs.append(f"Langfuse 側沒有放行 {app_ns} 的 chepb-backend 的 ingress 規則")
    elif not any(labels_match_selector(job_labels, sel) for sel in sources):
        errs.append(f"Langfuse 側的 ingress 沒有放行 {app_ns} 的 {HOUSEKEEPING}")
    return errs


def _memory_limit(docs: list[dict[str, Any]], name: str) -> tuple[str | None, int]:
    """CronJob 主容器的 limits.memory：(原字串, bytes)；CronJob 不見或沒寫上限時是 (None, 0)。"""
    cj = _find(docs, "CronJob", name)
    containers = pod_template(cj)["spec"].get("containers") or [] if cj else []
    raw = ((containers[0].get("resources") or {}).get("limits") or {}).get("memory") if containers else None
    return raw, parse_mem(raw)


def admin_nightly_memory_violations(docs: list[dict[str, Any]]) -> list[str]:
    raw, nightly = _memory_limit(docs, ADMIN_NIGHTLY)
    if raw is None:
        return [f"渲染結果沒有 CronJob {ADMIN_NIGHTLY}，或它沒有 limits.memory"]
    errs: list[str] = []
    for name in ADMIN_BOOTSTRAPS:
        want, limit = _memory_limit(docs, name)
        if want is None:
            errs.append(f"渲染結果沒有 CronJob {name}，或它沒有 limits.memory（推導不出 {ADMIN_NIGHTLY} 的下限）")
        elif nightly <= limit:
            errs.append(
                f"{ADMIN_NIGHTLY} 的 limits.memory={raw} 必須大於 {name} 的 {want}"
                "（同樣的解析再加常駐的 cron_runner；來源發布新版那天會 OOMKilled）"
            )
    return errs


def ndots_violations(docs: list[dict[str, Any]]) -> list[str]:
    templates = [(d, t) for d in docs if (t := pod_template(d)) is not None]
    if not templates:
        return ["渲染結果沒有任何 pod 範本"]
    errs: list[str] = []
    for doc, tmpl in templates:
        options = ((tmpl.get("spec") or {}).get("dnsConfig") or {}).get("options") or []
        raw = next((o.get("value") for o in options if o.get("name") == "ndots"), None)
        if raw is None or int(raw) > MAX_NDOTS:
            errs.append(
                f"{doc['kind']}/{doc['metadata']['name']} 的 dnsConfig ndots={raw or '未設（預設 5）'}，必須不大於 {MAX_NDOTS}"
                "（由 apps/components/pod-dns 套用；它要排在產生工作負載的 component 之後）"
            )
    return errs


def main() -> int:
    errs: list[tuple[str, str]] = []
    staging = kustomize_build(STAGING)
    prod = kustomize_build(PROD)
    errs += [(STAGING, e) for e in probe_violations(staging)]
    for overlay, docs in ((STAGING, staging), (PROD, prod)):
        errs += [(overlay, e) for e in data_init_violations(docs, DATA_INIT[overlay])]
        errs += [(overlay, e) for e in parse_worker_violations(docs)]
        errs += [(overlay, e) for e in housekeeping_langfuse_violations(docs, kustomize_build(LANGFUSE[overlay]))]
        errs += [(overlay, e) for e in admin_nightly_memory_violations(docs)]
        errs += [(overlay, e) for e in ndots_violations(docs)]
    for overlay, name in SEAWEEDFS.items():
        errs += [(overlay, e) for e in seaweedfs_probe_violations(kustomize_build(overlay), name)]
    for overlay, e in errs:
        print(f"[{SCRIPT_NAME}] ERROR: {overlay}: {e}", file=sys.stderr)
    if not errs:
        print(f"[{SCRIPT_NAME}] ✓ 探針 deadline、兩區 data-init、parse-worker 快取標籤與通道、SeaweedFS 探針、清除排程接得到 Langfuse、行政區同步記憶體上限、pod 的 ndots")
    return 1 if errs else 0


def _selftest() -> int:
    def probe(deadline: int = 870, args: list[str] | None = None, schedule: str = "*/15 * * * *") -> list[dict[str, Any]]:
        return [
            {
                "kind": "CronJob",
                "metadata": {"name": PROBE},
                "spec": {
                    "schedule": schedule,
                    "jobTemplate": {
                        "spec": {
                            "activeDeadlineSeconds": deadline,
                            "template": {
                                "spec": {
                                    "containers": [
                                        {"args": ["--duration", "720", "--per-sample-timeout", "90"] if args is None else args}
                                    ]
                                }
                            },
                        }
                    },
                },
            }
        ]

    assert probe_violations(probe()) == []
    assert probe_violations(probe(args=["--duration=720", "--per-sample-timeout=90"])) == [], "--flag=value 也要認得"
    assert probe_violations(probe(deadline=839)), "deadline 容不下 duration＋單發逾時＋30 秒必須擋"
    assert probe_violations(probe(deadline=840)) == [], "剛好等於需求量算容得下"
    assert probe_violations(probe(deadline=900)), "deadline 不小於 15 分鐘間隔必須擋"
    assert probe_violations(probe(args=[])), "args 沒明寫 duration／單發逾時必須擋"
    assert probe_violations(probe(args=["--duration", "720"])), "只寫一個也要擋"
    assert probe_violations(probe(schedule="0 * * * *")), "推導不出間隔必須擋，不能默默略過"
    assert probe_violations(probe(deadline=1200, schedule="*/30 * * * *")) == [], "間隔從 schedule 推導，不是寫死 15 分鐘"
    assert probe_violations([]), "CronJob 不見必須擋"

    def data_init(script: str) -> list[dict[str, Any]]:
        return [
            {
                "kind": "CronJob",
                "metadata": {"name": "staging-data-init"},
                "spec": {"jobTemplate": {"spec": {"template": {"spec": {"containers": [{"command": ["sh", "-c"], "args": [script]}]}}}}},
            }
        ]

    ok_script = "N=$(python -m chepb.cli.legal_corpus_count)\necho $N"
    assert data_init_violations(data_init(ok_script), "staging-data-init") == []
    assert data_init_violations(data_init("N=$(python -m chepb.cli.other_count)"), "staging-data-init")
    assert data_init_violations(data_init("echo legal_corpus_count"), "staging-data-init"), "只出現字樣、沒有真的呼叫不算"
    assert data_init_violations([], "staging-data-init")

    def workers(labels: dict[str, str], lanes: dict[str, str] | None = None) -> list[dict[str, Any]]:
        lanes = lanes if lanes is not None else PARSE_WORKERS
        return [
            {
                "kind": "Deployment",
                "metadata": {"name": name},
                "spec": {
                    "template": {
                        "metadata": {"labels": labels},
                        "spec": {"containers": [{"env": [{"name": LANE_ENV, "value": lanes[name]}]}]},
                    }
                },
            }
            for name in PARSE_WORKERS
        ]

    good = {"valkey-cache-access": "true"}
    assert parse_worker_violations(workers(good)) == []
    assert parse_worker_violations(workers({"valkey-cache-access": "false"}))
    assert parse_worker_violations(workers({}))
    assert parse_worker_violations([])
    assert parse_worker_violations(workers(good)[:2]), "少一個通道的 Deployment 必須失敗"
    assert parse_worker_violations(workers(good, {**PARSE_WORKERS, "chepb-parse-worker-vision": "oversize"})), "兩個 Deployment 同一通道必須失敗"
    assert parse_worker_violations(workers(good, {**PARSE_WORKERS, "chepb-parse-worker": ""})), "沒明寫通道必須失敗"
    def seaweed(
        startup: dict[str, Any] | None = None,
        readiness: dict[str, Any] | None = None,
        entrypoint: str = "weed server -s3 \\\n  -s3.port=8333 \\\n  -filer",
    ) -> list[dict[str, Any]]:
        s3 = {"httpGet": {"path": "/healthz", "port": 8333}}
        return [
            {
                "kind": "StatefulSet",
                "metadata": {"name": "chepb-seaweedfs"},
                "spec": {
                    "template": {
                        "spec": {
                            "containers": [
                                {
                                    "name": "seaweedfs",
                                    "startupProbe": s3 if startup is None else startup,
                                    "readinessProbe": s3 if readiness is None else readiness,
                                    "livenessProbe": {"httpGet": {"path": "/cluster/status", "port": 9333}},
                                }
                            ],
                            "volumes": [{"name": "config", "configMap": {"name": "chepb-seaweedfs-config"}}],
                        }
                    }
                },
            },
            {"kind": "ConfigMap", "metadata": {"name": "chepb-seaweedfs-config"}, "data": {"entrypoint.sh": entrypoint}},
        ]

    master = {"httpGet": {"path": "/cluster/status", "port": 9333}}
    assert seaweedfs_probe_violations(seaweed(), "chepb-seaweedfs") == []
    assert seaweedfs_probe_violations(seaweed(readiness=master), "chepb-seaweedfs"), "readiness 只看 master 必須擋"
    assert seaweedfs_probe_violations(seaweed(startup=master), "chepb-seaweedfs"), "startup 只看 master 必須擋"
    assert seaweedfs_probe_violations(
        seaweed(readiness={"httpGet": {"path": "/", "port": 8333}}), "chepb-seaweedfs"
    ), "S3 根路徑要簽章（403），不能當健康路由"
    assert seaweedfs_probe_violations(seaweed(readiness={"exec": {"command": ["true"]}}), "chepb-seaweedfs"), "改成 exec 必須擋"
    assert seaweedfs_probe_violations(
        seaweed(startup={"httpGet": {"path": "/readyz", "port": 8444}}, readiness={"httpGet": {"path": "/status", "port": 8444}},
                entrypoint="weed server -s3.port=8444"),
        "chepb-seaweedfs",
    ) == [], "S3 port 從 entrypoint.sh 推導，不是寫死 8333"
    assert seaweedfs_probe_violations(seaweed(entrypoint="weed server -filer"), "chepb-seaweedfs"), "推導不出 S3 port 必須擋，不能默默略過"
    assert seaweedfs_probe_violations([], "chepb-seaweedfs"), "StatefulSet 不見必須擋"
    env = [{"name": n, "value": "v"} for n in LANGFUSE_ENV]
    both = {"matchExpressions": [{"key": "app", "operator": "In", "values": ["chepb-backend", HOUSEKEEPING]}]}
    only_backend = {"matchLabels": {"app": "chepb-backend"}}
    peer = lambda ns: {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ns}}}  # noqa: E731

    def housekeeping(job_env: list[dict[str, Any]] = env, egress: dict[str, Any] = both, ingress: dict[str, Any] = both) -> list[str]:
        def pod(app: str, e: list[dict[str, Any]]) -> dict[str, Any]:
            return {"metadata": {"labels": {"app": app}}, "spec": {"containers": [{"env": e}]}}

        app_docs = [
            {"kind": "Deployment", "metadata": {"name": "chepb-backend", "namespace": "ns"},
             "spec": {"template": pod("chepb-backend", env)}},
            {"kind": "CronJob", "metadata": {"name": HOUSEKEEPING},
             "spec": {"jobTemplate": {"spec": {"template": pod(HOUSEKEEPING, job_env)}}}},
            {"kind": "NetworkPolicy", "metadata": {"name": "e"},
             "spec": {"podSelector": egress, "egress": [{"to": [peer("lf")]}]}},
        ]
        lf_docs = [
            {"kind": "NetworkPolicy", "metadata": {"name": "i", "namespace": "lf"},
             "spec": {"ingress": [{"from": [{**peer("ns"), "podSelector": ingress}]}]}}
        ]
        return housekeeping_langfuse_violations(app_docs, lf_docs)

    assert housekeeping() == []
    assert len(housekeeping(job_env=[])) == 2, "兩個 env 缺了都要報"
    assert housekeeping(job_env=[env[0], {"name": LANGFUSE_ENV[1], "value": "other"}]), "值與 backend 不同必須擋"
    assert housekeeping(egress=only_backend), "egress 沒放行排程必須擋"
    assert housekeeping(ingress=only_backend), "ingress 沒放行排程必須擋"
    assert housekeeping_langfuse_violations([], []), "資源不見必須擋"

    def admin_jobs(nightly: str | None, bootstrap: str | None = "1Gi") -> list[dict[str, Any]]:
        def job(name: str, memory: str | None) -> dict[str, Any]:
            resources = {"limits": {"memory": memory}} if memory else {}
            pod = {"spec": {"containers": [{"resources": resources}]}}
            return {"kind": "CronJob", "metadata": {"name": name}, "spec": {"jobTemplate": {"spec": {"template": pod}}}}

        return [job(ADMIN_NIGHTLY, nightly), *(job(n, bootstrap) for n in ADMIN_BOOTSTRAPS)]

    assert admin_nightly_memory_violations(admin_jobs("1536Mi")) == []
    assert len(admin_nightly_memory_violations(admin_jobs("512Mi"))) == 2, "兩支補空窗排程都要比"
    assert admin_nightly_memory_violations(admin_jobs("1Gi")), "相等時容不下常駐的 cron_runner，必須擋"
    assert admin_nightly_memory_violations(admin_jobs(None)), "沒寫上限會吃到 LimitRange 的 512Mi，必須擋"
    assert admin_nightly_memory_violations(admin_jobs("1536Mi", None)), "推導不出下限必須擋，不能默默略過"
    assert admin_nightly_memory_violations(admin_jobs("1536Mi")[:2]), "少一支補空窗排程必須擋"
    assert admin_nightly_memory_violations([]), "CronJob 不見必須擋"

    def workloads(ndots: str | None) -> list[dict[str, Any]]:
        dns = {"dnsConfig": {"options": [{"name": "ndots", "value": ndots}]}} if ndots else {}
        tmpl = {"spec": {"containers": [], **dns}}
        plain = [{"kind": k, "metadata": {"name": "w"}, "spec": {"template": tmpl}} for k in ("Deployment", "StatefulSet", "Job")]
        cron = {"kind": "CronJob", "metadata": {"name": "w"}, "spec": {"jobTemplate": {"spec": {"template": tmpl}}}}
        return [*plain, cron, {"kind": "Service", "metadata": {"name": "w"}, "spec": {}}]

    assert ndots_violations(workloads("2")) == []
    assert len(ndots_violations(workloads(None))) == 4, "沒設就是預設 5，四種工作負載都要擋"
    assert ndots_violations(workloads("5")), "明寫 5 也要擋"
    assert ndots_violations([]), "推導不出工作負載必須擋"
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
