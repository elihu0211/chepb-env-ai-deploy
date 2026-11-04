#!/usr/bin/env python3
"""
check-workload-runtime-expectations.py

三條「清單必須這樣寫，否則執行期默默壞掉」的部署側期望（原本是程式碼庫的 pytest，守的卻是清單，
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
from _np_manifest_lib import kustomize_build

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


def main() -> int:
    errs: list[tuple[str, str]] = []
    staging = kustomize_build(STAGING)
    prod = kustomize_build(PROD)
    errs += [(STAGING, e) for e in probe_violations(staging)]
    for overlay, docs in ((STAGING, staging), (PROD, prod)):
        errs += [(overlay, e) for e in data_init_violations(docs, DATA_INIT[overlay])]
        errs += [(overlay, e) for e in parse_worker_violations(docs)]
    for overlay, e in errs:
        print(f"[{SCRIPT_NAME}] ERROR: {overlay}: {e}", file=sys.stderr)
    if not errs:
        print(f"[{SCRIPT_NAME}] ✓ 探針 deadline、兩區 data-init、parse-worker 快取標籤與通道")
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
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
