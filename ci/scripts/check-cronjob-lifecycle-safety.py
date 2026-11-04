#!/usr/bin/env python3
"""
check-cronjob-lifecycle-safety.py

Structural invariants for every authored CronJob (base manifests, not overlay
patch fragments -- a "complete" spec is one with a `schedule` and a container that
declares an `image`; the gate must not depend on the history limits themselves,
or a CronJob that forgets them escapes every check, as housekeeping-frequent did):

0. Must declare both `successfulJobsHistoryLimit` and `failedJobsHistoryLimit`.
   Left to the API defaults (3/1) the history is unreviewed; the last failed Job
   is what stays around for post-mortem (pod status beyond Loki), so say so.

1. Must NOT set both `ttlSecondsAfterFinished` and `successfulJobsHistoryLimit`/
   `failedJobsHistoryLimit`. 2026-07-16 audit found `ttlSecondsAfterFinished` set
   far shorter than the schedule interval on ~10 of 12 CronJobs, so the TTL
   controller deleted completed Job objects before the next run -- making
   `successfulJobsHistoryLimit: 3` show 0-1 jobs instead of 3 during an incident.
   Fix (MR !3877): rely on `successfulJobsHistoryLimit`/`failedJobsHistoryLimit`
   alone (native CronJob-controller GC); never combine with a TTL.
   Exempt: `spec.suspend: true`. A suspended CronJob has no "next scheduled run"
   for the TTL to pre-empt; it is only a spec template for manual
   `kubectl create job --from=cronjob` runs, and those one-off Jobs need the TTL
   (without it a finished Job pins its image forever -- the 2026-08-28 prod
   disk-full incident).

2b. The `--time-budget-seconds` values a CronJob's own command hands to its phases
   must fit inside `jobTemplate.spec.activeDeadlineSeconds`, with room left over
   for the unbudgeted work in the same Job (per-phase process startup, final
   cleanup, pod scheduling). 2026-09-05: chepb-kg-extraction had
   7200 + 18000 + 3600 == 28800 == activeDeadlineSeconds, i.e. zero slack, plus a
   fourth phase carrying no budget at all -- while the manifest comment still
   claimed the budgets "are controlled to stay within it". That claim was true
   when written (three phases, 7h < 8h) and silently stopped being true when the
   fourth phase was added. A comment cannot hold this invariant; this check can.
   Required slack scales with the number of budgeted phases (60s each, ~2x the
   ~30s/phase interpreter+transformers startup measured in prod on 2026-09-03)
   rather than being a flat magic number.

3. `concurrencyPolicy: Forbid` requires `jobTemplate.spec.activeDeadlineSeconds`,
   unless `spec.suspend: true`. Without a deadline, a hung command runs forever;
   combined with Forbid, every future scheduled run is silently skipped
   (node-image-prune / pod-cleanup, fixed in the same MR). A suspended CronJob
   never auto-schedules, so a missing wall clock cannot skip future runs;
   stall handling stays inside the container (`--stall-seconds`).

Usage (from repo root):
  python3 ci/scripts/check-cronjob-lifecycle-safety.py [<k8s-dir>]
  python3 ci/scripts/check-cronjob-lifecycle-safety.py --selftest

Exit 0: no violations. Exit 1: at least one CronJob violates a rule.
Dependencies: python3 + pyyaml
"""
from __future__ import annotations

import re
import sys

from _np_manifest_lib import load_all_docs
from _paths import MANIFEST_DIRS

SCRIPT_NAME = "check-cronjob-lifecycle-safety"


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


def is_complete_cronjob_spec(doc: dict) -> bool:
    """Gate out overlay patch fragments -- only base files declare this key."""
    if doc.get("kind") != "CronJob":
        return False
    spec = doc.get("spec") or {}
    if not spec.get("schedule"):
        return False
    pod_spec = (((spec.get("jobTemplate") or {}).get("spec") or {}).get("template") or {}).get("spec") or {}
    return any(c.get("image") for c in pod_spec.get("containers") or [])


def check_history_limits_declared(doc: dict) -> str | None:
    spec = doc.get("spec") or {}
    missing = [
        key
        for key in ("successfulJobsHistoryLimit", "failedJobsHistoryLimit")
        if spec.get(key) is None
    ]
    if missing:
        return (
            f"missing {', '.join(missing)} -- declare both explicitly (GC is the history "
            "limit, never ttlSecondsAfterFinished; see rule 1)."
        )
    return None


def check_ttl_history_conflict(doc: dict) -> str | None:
    spec = doc.get("spec") or {}
    if spec.get("suspend") is True:
        # 永不排程：沒有「下一次排程前被 TTL 刪掉」這件事，TTL 反而是手動 Job 的必要保險。
        return None
    job_spec = ((spec.get("jobTemplate") or {}).get("spec")) or {}
    has_ttl = job_spec.get("ttlSecondsAfterFinished") is not None
    has_history_limit = (
        spec.get("successfulJobsHistoryLimit") is not None
        or spec.get("failedJobsHistoryLimit") is not None
    )
    if has_ttl and has_history_limit:
        return (
            "sets both ttlSecondsAfterFinished AND successfulJobsHistoryLimit/"
            "failedJobsHistoryLimit -- the TTL controller can delete a completed "
            "Job before the next scheduled run, making the history limit lie. "
            "Drop ttlSecondsAfterFinished; historyLimit alone does the GC."
        )
    return None


def check_forbid_needs_deadline(doc: dict) -> str | None:
    spec = doc.get("spec") or {}
    if spec.get("suspend") is True:
        # 暫停中的 CronJob（如 golden eval 的 base 範本；staging 的 nightly 排程參數與啟用由 overlay 的 patch
        # 覆蓋，本檢查只看 base 的完整 spec，所以仍是 suspend）沒有「下一次排程被卡住」這件事；牆鐘上限反而會在
        # 進度正常時把長跑砍掉。golden eval 在 staging 啟用排程後沒有 activeDeadlineSeconds 是刻意的：改由
        # --stall-seconds 單題斷路，加 GoldenEvalNightlyStale 告警（36 小時沒有成功完成）把卡住逼出來。
        return None
    job_spec = ((spec.get("jobTemplate") or {}).get("spec")) or {}
    if spec.get("concurrencyPolicy") == "Forbid" and job_spec.get("activeDeadlineSeconds") is None:
        return (
            "concurrencyPolicy: Forbid with no jobTemplate.spec.activeDeadlineSeconds "
            "-- a hung run blocks every future scheduled run indefinitely. "
            "Add an activeDeadlineSeconds shorter than the schedule interval."
        )
    return None


#: Slack that must remain after every budgeted phase spends its full budget, per
#: budgeted phase. Each phase is its own `python -m` process; prod measured ~30s of
#: interpreter + transformers import per phase on 2026-09-03 (4 phases, ~120s total).
#: 60s each is ~2x that, and scales with the phase count instead of being a flat
#: constant that quietly stops being enough when a phase is added.
MIN_SLACK_SECONDS_PER_BUDGETED_PHASE = 60


def _declared_time_budgets(doc: dict) -> list[int]:
    """Every `--time-budget-seconds N` the CronJob's own command passes to a phase."""
    job_spec = ((doc.get("spec") or {}).get("jobTemplate") or {}).get("spec") or {}
    template_spec = (job_spec.get("template") or {}).get("spec") or {}
    budgets: list[int] = []
    for container in template_spec.get("containers") or []:
        blob = " ".join(str(part) for part in (container.get("command") or []) + (container.get("args") or []))
        for match in re.finditer(r"--time-budget-seconds[=\s]+(\d+)", blob):
            budgets.append(int(match.group(1)))
    return budgets


def check_time_budgets_fit_in_deadline(doc: dict) -> str | None:
    budgets = _declared_time_budgets(doc)
    if not budgets:
        # 沒有任何相宣告時間預算 → 這條不變式無從談起（activeDeadlineSeconds 本身
        # 由 check_forbid_needs_deadline 負責）。
        return None
    job_spec = ((doc.get("spec") or {}).get("jobTemplate") or {}).get("spec") or {}
    deadline = job_spec.get("activeDeadlineSeconds")
    if deadline is None:
        return None
    total = sum(budgets)
    required_slack = MIN_SLACK_SECONDS_PER_BUDGETED_PHASE * len(budgets)
    if total + required_slack > deadline:
        return (
            f"time budgets total {total}s across {len(budgets)} phase(s) but "
            f"activeDeadlineSeconds is {deadline}s -- only {deadline - total}s of slack, "
            f"and {required_slack}s is needed for per-phase process startup and cleanup. "
            "Shrink the phase budgets (the deliberate design is to converge a backlog "
            "across several scheduled runs, not to widen activeDeadlineSeconds)."
        )
    return None


def check_day_of_month_and_week_not_both_restricted(doc: dict) -> str | None:
    """cron 對 day-of-month 與 day-of-week 是 OR 不是 AND。

    兩欄都限制時（例如 `0 20 1-7 * 0`，意圖是「每月第一個週日」）POSIX cron 會在
    **兩者任一命中**時觸發——實際是「每個週日」加上「每月 1–7 日」，約每月 11–12 次。
    Kubernetes 用 robfig/cron 實作，語意與 POSIX 一致。

    2026-09-01 實測撞上：chepb-ingest-statute-versions 原本寫 `0 20 1-7 * 0`，該 Job 每次
    要爬 MOENV 官網數十分鐘，多跑一個數量級不只浪費，也是對對方站台的無謂壓力。

    cron 沒有「第 N 個星期幾」的語法。要每月一次就固定日（`0 20 1 * *`），要每週一次就
    只限 day-of-week，不要兩欄都寫。
    """
    schedule = (doc.get("spec") or {}).get("schedule")
    if not isinstance(schedule, str):
        return None
    fields = schedule.split()
    if len(fields) != 5:
        return None
    day_of_month, day_of_week = fields[2], fields[4]
    if day_of_month.strip() in ("*", "?") or day_of_week.strip() in ("*", "?"):
        return None
    return (
        f"schedule {schedule!r} restricts both day-of-month ({day_of_month}) and "
        f"day-of-week ({day_of_week}); cron ORs these fields, so this fires on every "
        f"matching weekday AND every matching day-of-month -- far more often than "
        f"'the Nth weekday of the month'. Restrict only one field."
    )


CHECKS = (
    check_history_limits_declared,
    check_ttl_history_conflict,
    check_day_of_month_and_week_not_both_restricted,
    check_forbid_needs_deadline,
    check_time_budgets_fit_in_deadline,
)



def main() -> int:
    k8s_dir = sys.argv[1] if len(sys.argv) > 1 else "."

    info(f"Scanning CronJob specs in {k8s_dir} ...")
    docs = [d for d in load_all_docs(k8s_dir, MANIFEST_DIRS) if is_complete_cronjob_spec(d)]
    if not docs:
        info("No CronJob specs found -- nothing to check.")
        return 0

    failed = False
    for doc in sorted(docs, key=lambda d: (d.get("metadata") or {}).get("name", "")):
        name = (doc.get("metadata") or {}).get("name", "<unnamed>")
        violations = [msg for check in CHECKS if (msg := check(doc))]
        if violations:
            failed = True
            for msg in violations:
                error(f"  ✗ {name}: {msg}")
        else:
            info(f"  ✓ {name}")

    if failed:
        error("Some CronJobs violate lifecycle-safety rules. See ci/scripts/check-cronjob-lifecycle-safety.py docstring.")
        return 1

    info("All CronJob specs pass lifecycle-safety checks. ✓")
    return 0


def _selftest() -> int:
    base = {
        "kind": "CronJob",
        "metadata": {"name": "x"},
        "spec": {
            "schedule": "0 * * * *",
            "concurrencyPolicy": "Forbid",
            "successfulJobsHistoryLimit": 3,
            "failedJobsHistoryLimit": 1,
            "jobTemplate": {
                "spec": {
                    "activeDeadlineSeconds": 60,
                    "template": {"spec": {"containers": [{"name": "c", "image": "x"}]}},
                }
            },
        },
    }
    assert is_complete_cronjob_spec(base)
    assert check_history_limits_declared(base) is None
    no_limits = {**base, "spec": {k: v for k, v in base["spec"].items() if not k.endswith("HistoryLimit")}}
    assert is_complete_cronjob_spec(no_limits), "gate must not depend on the history limits"
    assert check_history_limits_declared(no_limits) is not None, "missing history limits must be flagged"
    only_success = {**base, "spec": {k: v for k, v in base["spec"].items() if k != "failedJobsHistoryLimit"}}
    assert check_history_limits_declared(only_success) is not None, "failedJobsHistoryLimit is required too"
    assert not is_complete_cronjob_spec({"kind": "CronJob", "spec": {}}), (
        "patch fragment without schedule/image must be gated out"
    )
    assert check_ttl_history_conflict(base) is None
    assert check_forbid_needs_deadline(base) is None

    with_ttl = {**base, "spec": {**base["spec"], "jobTemplate": {"spec": {"activeDeadlineSeconds": 60, "ttlSecondsAfterFinished": 600}}}}
    assert check_ttl_history_conflict(with_ttl) is not None, "ttl + historyLimit together must be flagged"

    no_deadline = {**base, "spec": {**base["spec"], "jobTemplate": {"spec": {}}}}
    assert check_forbid_needs_deadline(no_deadline) is not None, "Forbid without activeDeadlineSeconds must be flagged"

    def _sched(expr: str) -> dict:
        return {**base, "spec": {**base["spec"], "schedule": expr}}

    # OR 陷阱：兩欄都限制。
    assert check_day_of_month_and_week_not_both_restricted(_sched("0 20 1-7 * 0")) is not None, (
        "restricting both day-of-month and day-of-week must be flagged (cron ORs them)"
    )
    # 只限其中一欄，或兩欄皆 *，都是明確語意。
    for ok in ("0 20 1 * *", "0 14 * * 6", "0 15 1,16 * *", "*/30 * * * *", "0 3 1 1 *"):
        assert check_day_of_month_and_week_not_both_restricted(_sched(ok)) is None, ok
    # 沒有 schedule（或欄位數不對）不是本檢查的職責。
    assert check_day_of_month_and_week_not_both_restricted(base) is None

    allow_policy = {**base, "spec": {**base["spec"], "concurrencyPolicy": "Allow", "jobTemplate": {"spec": {}}}}
    assert check_forbid_needs_deadline(allow_policy) is None, "Allow policy never needs a deadline"

    suspended = {**base, "spec": {**base["spec"], "suspend": True, "jobTemplate": {"spec": {}}}}
    assert check_forbid_needs_deadline(suspended) is None, "suspended Forbid CronJob may omit activeDeadlineSeconds"
    suspended_ttl = {**with_ttl, "spec": {**with_ttl["spec"], "suspend": True}}
    assert check_ttl_history_conflict(suspended_ttl) is None, (
        "suspended CronJob (manual-Job template) may carry ttl alongside historyLimit"
    )

    def _budgeted(deadline: int, *budgets: int) -> dict:
        cmd = ["sh", "-c", "\n".join(f"python -m x --time-budget-seconds {b}" for b in budgets)]
        return {
            **base,
            "spec": {
                **base["spec"],
                "jobTemplate": {
                    "spec": {
                        "activeDeadlineSeconds": deadline,
                        "template": {"spec": {"containers": [{"name": "c", "command": cmd}]}},
                    }
                },
            },
        }

    # 2026-09-05 kg-extraction 的實際形狀：總和恰好等於 activeDeadlineSeconds，餘裕 0。
    assert check_time_budgets_fit_in_deadline(_budgeted(28800, 7200, 18000, 3600)) is not None, (
        "budgets summing to exactly activeDeadlineSeconds must be flagged"
    )
    assert check_time_budgets_fit_in_deadline(_budgeted(28800, 7200, 18000, 3600, 1800)) is not None, (
        "budgets exceeding activeDeadlineSeconds must be flagged"
    )
    # 修正後的配置：27900 + 4x60 = 28140 <= 28800。
    assert check_time_budgets_fit_in_deadline(_budgeted(28800, 7200, 16200, 1800, 2700)) is None
    # 餘裕剛好等於下限 → 通過（邊界為 <=）。
    assert check_time_budgets_fit_in_deadline(_budgeted(1000, 940)) is None
    assert check_time_budgets_fit_in_deadline(_budgeted(1000, 941)) is not None
    # 沒有任何時間預算的 CronJob 不受這條約束。
    assert check_time_budgets_fit_in_deadline(base) is None

    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    sys.exit(main())
