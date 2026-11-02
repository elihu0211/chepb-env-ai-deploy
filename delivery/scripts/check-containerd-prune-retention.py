#!/usr/bin/env python3
"""
check-containerd-prune-retention.py

守住 infra/k8s/infrastructure/base/monitoring/cronjob-containerd-image-prune.yaml 的兩件事。

1. 保留視窗 RETAIN_SECONDS 的上下限（各值都是從別處讀出來的，不是手抄副本）：
   - 下限：所有 Job／CronJob 的 ttlSecondsAfterFinished，以及 stale-job-reaper 的
     STALE_THRESHOLD_SECONDS。Pod 物件還在、容器卻已被移除，`kubectl logs` 就回
     `unable to retrieve container logs`（2026-10-01 staging 實測：已結束的 100 個 Pod
     有 96 個節點上已無任何容器）。視窗短於這些值，就是在這些 Pod 物件還活著的期間讀不到 log。
   - 上限：kubelet 的 imageMaximumGCAge（infra/hosts/k8s-node/kubelet/*/50-chepb-node.conf）。
     視窗長過「映像未被使用 N 天一律回收」，容器就把映像釘過了 kubelet 的回收期限。

2. 行為：把該 CronJob 的 shell 腳本用假 crictl 實跑，確認
   - 只移除「完成時間」超過視窗的 Exited container（視窗算的是結束後多久；只看 createdAt
     會把每個 Job 的可讀時間砍掉它自己的執行時間）；
   - 時間戳解析在閏日、八／九月（八進位陷阱）、跨年、2100（非閏年）邊界都對；
   - 讀不懂時間的、inspect 失敗的、Running 的一律不動；
   - 只對已經沒有 container 的 NotReady sandbox 下 `crictl rmp`（containerd 的
     RemovePodSandbox 會連 sandbox 內所有 container 一起移除）。
   只做靜態檢查擋不住這支腳本的邏輯錯誤——2026-10-01 的缺陷就是邏輯本身（每 5 分鐘清光所有
   Exited container），不是任何一個可以 grep 的字面值。

用法（repo root）：
  python3 infra/delivery/scripts/check-containerd-prune-retention.py
  python3 infra/delivery/scripts/check-containerd-prune-retention.py --selftest

Exit 0：通過。Exit 1：至少一項違規。
Dependencies: python3 + pyyaml + 系統 sh
"""
from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from _np_manifest_lib import load_all_docs
from _paths import REPO_ROOT

SCRIPT_NAME = "check-containerd-prune-retention"
PRUNE_CRONJOB = "containerd-image-prune"
PRUNE_CONTAINER = "prune"
REAPER_CRONJOB = "stale-job-reaper"
KUBELET_CONF_GLOB = "infra/hosts/k8s-node/kubelet/*/50-chepb-node.conf"


def info(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}")


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


# ── 從 manifest 讀值 ──────────────────────────────────────────────────────────


def _pod_spec(doc: dict[str, Any]) -> dict[str, Any]:
    return ((((doc.get("spec") or {}).get("jobTemplate") or {}).get("spec") or {}).get("template") or {}).get("spec") or {}


def _env(container: dict[str, Any], name: str) -> str | None:
    for e in container.get("env") or []:
        if e.get("name") == name:
            return str(e.get("value"))
    return None


def find_cronjob_container(docs: list[dict[str, Any]], cronjob: str, container: str) -> dict[str, Any] | None:
    """只認帶完整 container 規格的那份（排除 overlay 的 patch 片段）。"""
    found = [
        c
        for d in docs
        if d.get("kind") == "CronJob" and (d.get("metadata") or {}).get("name") == cronjob
        for c in _pod_spec(d).get("containers") or []
        if c.get("name") == container
    ]
    return found[0] if len(found) == 1 else None


def job_ttls(docs: list[dict[str, Any]]) -> dict[str, int]:
    """所有 Job／CronJob 範本宣告的 ttlSecondsAfterFinished（名稱 → 秒）。"""
    out: dict[str, int] = {}
    for d in docs:
        kind, name = d.get("kind"), (d.get("metadata") or {}).get("name", "<unnamed>")
        spec = d.get("spec") or {}
        if kind == "Job":
            ttl = spec.get("ttlSecondsAfterFinished")
        elif kind == "CronJob":
            ttl = ((spec.get("jobTemplate") or {}).get("spec") or {}).get("ttlSecondsAfterFinished")
        else:
            continue
        if isinstance(ttl, int):
            out[f"{kind}/{name}"] = max(ttl, out.get(f"{kind}/{name}", 0))
    return out


_DURATION_PART = re.compile(r"(\d+)(h|m|s)")


def parse_go_duration(text: str) -> int | None:
    """kubelet 設定的 `168h`／`2m` 這類寫法 → 秒。不認得就回 None（呼叫端視為錯誤，不是略過）。"""
    parts = _DURATION_PART.findall(text.strip())
    if not parts or "".join(n + u for n, u in parts) != text.strip():
        return None
    return sum(int(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in parts)


def kubelet_max_gc_ages(root: Path) -> tuple[dict[str, int], list[str]]:
    ages: dict[str, int] = {}
    problems: list[str] = []
    for path in sorted(root.glob(KUBELET_CONF_GLOB)):
        rel = str(path.relative_to(root))
        raw = (yaml.safe_load(path.read_text()) or {}).get("imageMaximumGCAge")
        secs = parse_go_duration(str(raw)) if raw is not None else None
        if secs is None:
            problems.append(f"{rel}: 讀不到可解析的 imageMaximumGCAge（得到 {raw!r}）；上限無從推導")
        else:
            ages[rel] = secs
    if not ages and not problems:
        problems.append(f"{KUBELET_CONF_GLOB} 一個檔案都沒找到；imageMaximumGCAge 上限無從推導")
    return ages, problems


def check_retention_bounds(retain: int, floors: dict[str, int], ceilings: dict[str, int]) -> list[str]:
    out = []
    for name, secs in sorted(floors.items()):
        if retain < secs:
            out.append(
                f"RETAIN_SECONDS={retain} < {name} 的 {secs}：該 Job 的 Pod 物件還在，容器卻先被移除，`kubectl logs` 讀不到"
            )
    for name, secs in sorted(ceilings.items()):
        if retain > secs:
            out.append(f"RETAIN_SECONDS={retain} > {name} 的 imageMaximumGCAge {secs}：容器釘住映像的時間超過 kubelet 的回收期限")
    return out


# ── 行為：用假 crictl 實跑腳本 ────────────────────────────────────────────────

_FAKE_CRICTL = r"""#!/bin/sh
# 假 crictl：資料在 $FAKE_DIR，rm／rmp 記到 calls.log。rmp 會連 sandbox 內的 container 一起
# 移除（與 containerd 的 RemovePodSandbox 一致），並另記 rmp-cascade 供檢查。
D="$FAKE_DIR"
T=$(printf '\t')
[ "$1" = "--config" ] && shift 2
cmd=$1; shift
lower() { printf '%s' "$1" | tr 'A-Z' 'a-z'; }
case "$cmd" in
  images) echo sha256:fake ;;
  ps)
    state=""; pod=""
    while [ $# -gt 0 ]; do
      case "$1" in --state) state=$(lower "$2"); shift ;; --pod) pod=$2; shift ;; esac
      shift
    done
    while IFS="$T" read -r id sb st fin cre name; do
      [ -n "$id" ] || continue
      [ -z "$state" ] || [ "$(lower "$st")" = "$state" ] || continue
      [ -z "$pod" ] || [ "$sb" = "$pod" ] || continue
      echo "$id"
    done < "$D/containers.tsv" ;;
  pods)
    state=""
    while [ $# -gt 0 ]; do
      case "$1" in --state) state=$(lower "$2"); shift ;; esac
      shift
    done
    while IFS="$T" read -r id st; do
      [ -n "$id" ] || continue
      [ -z "$state" ] || [ "$(lower "$st")" = "$state" ] || continue
      echo "$id"
    done < "$D/sandboxes.tsv" ;;
  inspect)
    for a in "$@"; do id=$a; done
    if grep -qx "$id" "$D/inspect_fail"; then echo "rpc error: code = NotFound" >&2; exit 1; fi
    while IFS="$T" read -r cid sb st fin cre name; do
      if [ "$cid" = "$id" ]; then printf '%s %s %s\n' "$fin" "$cre" "$name"; exit 0; fi
    done < "$D/containers.tsv"
    echo "rpc error: code = NotFound" >&2; exit 1 ;;
  rm)
    for id in "$@"; do
      echo "rm $id" >> "$D/calls.log"
      grep -v "^$id$T" "$D/containers.tsv" > "$D/c.tmp"; mv "$D/c.tmp" "$D/containers.tsv"
    done ;;
  rmp)
    for id in "$@"; do
      echo "rmp $id" >> "$D/calls.log"
      while IFS="$T" read -r cid sb st fin cre name; do
        [ "$sb" = "$id" ] && echo "rmp-cascade $cid" >> "$D/calls.log"
      done < "$D/containers.tsv"
      grep -v "$T$id$T" "$D/containers.tsv" > "$D/c.tmp"; mv "$D/c.tmp" "$D/containers.tsv"
      grep -v "^$id$T" "$D/sandboxes.tsv" > "$D/s.tmp"; mv "$D/s.tmp" "$D/sandboxes.tsv"
    done ;;
  *) echo "fake crictl: unsupported subcommand $cmd" >&2; exit 2 ;;
esac
"""

_FAKE_DATE = """#!/bin/sh
if [ "$1" = "+%s" ]; then echo "$FAKE_NOW"; exit 0; fi
exec /bin/date "$@"
"""


@dataclass(frozen=True)
class Ctr:
    id: str
    sandbox: str
    finished: str = ""
    created: str = ""
    state: str = "Exited"
    pod: str = "ns/pod"


@dataclass(frozen=True)
class RunResult:
    rc: int
    removed: frozenset[str]
    removed_sandboxes: frozenset[str]
    cascaded: frozenset[str]
    stdout: str
    stderr: str


def iso(epoch: int, frac: str = "") -> str:
    """crictl 實際輸出的樣子：UTC、RFC3339Nano（小數位尾端的 0 會被省略）。"""
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + frac + "Z"


def run_prune(
    script: str,
    *,
    retain: int,
    now: int,
    containers: list[Ctr],
    sandboxes: dict[str, str],
    inspect_fail: tuple[str, ...] = (),
) -> RunResult:
    with tempfile.TemporaryDirectory(prefix="prune-check-") as td:
        root = Path(td)
        (root / "bin").mkdir()
        fake = root / "fake"
        fake.mkdir()
        for name, body in (("crictl", _FAKE_CRICTL), ("date", _FAKE_DATE)):
            p = root / "bin" / name
            p.write_text(body)
            p.chmod(0o755)
        (fake / "containers.tsv").write_text(
            "".join(f"{c.id}\t{c.sandbox}\t{c.state}\t{c.finished}\t{c.created}\t{c.pod}\n" for c in containers)
        )
        (fake / "sandboxes.tsv").write_text("".join(f"{i}\t{s}\n" for i, s in sandboxes.items()))
        (fake / "inspect_fail").write_text("".join(f"{i}\n" for i in inspect_fail))
        (fake / "calls.log").write_text("")
        # 腳本寫死 /tmp/…（容器內是 emptyDir）；這裡改寫進暫存目錄，避免多個行程並行時互相覆寫。
        proc = subprocess.run(
            ["sh", "-c", script.replace("/tmp/", f"{root}/")],
            env={
                **os.environ,
                "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
                "FAKE_DIR": str(fake),
                "FAKE_NOW": str(now),
                "RETAIN_SECONDS": str(retain),
            },
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
        )
        calls = (fake / "calls.log").read_text().split("\n")
        pick = lambda prefix: frozenset(c.split(" ", 1)[1] for c in calls if c.startswith(prefix + " "))  # noqa: E731
        return RunResult(proc.returncode, pick("rm"), pick("rmp"), pick("rmp-cascade"), proc.stdout, proc.stderr)


_NOW = int(dt.datetime(2026, 10, 1, 14, 20, 0, tzinfo=dt.timezone.utc).timestamp())


def check_behavior(script: str, retain: int) -> list[str]:
    out: list[str] = []
    old = _NOW - retain - 3600

    containers = [
        Ctr("fresh", "sbA", iso(_NOW - 300, ".5"), iso(_NOW - 310, ".25")),
        # 建立時間早於視窗、剛結束：只看 createdAt 的實作會在這裡誤刪（視窗算的是「結束後」）。
        Ctr("longrun", "sbE", iso(_NOW - 120, ".123456789"), iso(_NOW - retain - 7200)),
        Ctr("old", "sbB", iso(old, ".987654321"), iso(old - 600)),
        Ctr("old2", "sbE", iso(old, ""), iso(old - 600)),
        Ctr("edge_exact", "sbF", iso(_NOW - retain), iso(_NOW - retain - 60)),
        Ctr("edge_in", "sbF", iso(_NOW - retain + 1), iso(_NOW - retain - 60)),
        Ctr("edge_out", "sbF", iso(_NOW - retain - 1), iso(_NOW - retain - 60)),
        # 從未啟動成功：沒有完成時間，退回 createdAt。
        Ctr("never_old", "sbG", "0001-01-01T00:00:00Z", iso(old)),
        Ctr("never_new", "sbG", "0001-01-01T00:00:00Z", iso(_NOW - 600)),
        Ctr("garbage", "sbH", "garbage", "garbage"),
        Ctr("vanished", "sbH", iso(old), iso(old - 600)),
        Ctr("running_old", "sbD", iso(old), iso(old - 600), state="Running"),
    ]
    sandboxes = {
        "sbA": "NotReady",
        "sbB": "NotReady",
        "sbC": "NotReady",  # 空殼
        "sbD": "Ready",
        "sbE": "NotReady",
        "sbF": "NotReady",
        "sbG": "NotReady",
        "sbH": "NotReady",
    }
    r = run_prune(script, retain=retain, now=_NOW, containers=containers, sandboxes=sandboxes, inspect_fail=("vanished",))
    if r.rc != 0:
        out.append(f"腳本 exit {r.rc}（個別 container 失敗不該中止整輪）：{r.stderr.strip()[:300]}")
    expect_removed = {"old", "old2", "edge_out", "never_old"}
    expect_kept = {c.id for c in containers} - expect_removed
    for cid in sorted(r.removed - expect_removed):
        out.append(f"不該移除的 container 被移除了：{cid}（完成時間在視窗內／讀不懂／inspect 失敗／仍在 Running）")
    for cid in sorted(expect_removed - r.removed):
        out.append(f"該移除的 container 沒被移除：{cid}（完成時間早於視窗）")
    # sbB 的唯一 container 這輪被清掉 → 空殼可移除；sbC 本來就空；其餘仍有 container。
    expect_sb = {"sbB", "sbC"}
    for sid in sorted(r.removed_sandboxes - expect_sb):
        out.append(f"不該移除的 sandbox 被移除了：{sid}（內有視窗內的 container，rmp 會連它們一起刪）")
    for sid in sorted(expect_sb - r.removed_sandboxes):
        out.append(f"該移除的空殼 sandbox 沒被移除：{sid}")
    for cid in sorted(r.cascaded):
        out.append(f"crictl rmp 連帶移除了 container {cid}（只該對已經沒有 container 的 sandbox 下 rmp）")
    del expect_kept

    # 時間戳解析的邊界：每組都放一個「剛好過期 1 秒」與「剛好還在 1 秒」，期望值由 Python 的
    # datetime 算出。八／九月與 08 時分秒是 POSIX 算術的八進位陷阱；2028-02-29 是閏日；
    # 2100 不是閏年。
    for label, now_dt in (
        ("閏日", dt.datetime(2028, 3, 2, 0, 0, 30)),
        ("八九月與八進位", dt.datetime(2026, 8, 9, 8, 8, 8)),
        ("九月", dt.datetime(2026, 9, 10, 12, 0, 0)),
        ("跨年", dt.datetime(2027, 1, 2, 0, 0, 0)),
        ("2100 非閏年", dt.datetime(2100, 3, 2, 0, 0, 0)),
        ("二月底", dt.datetime(2026, 3, 1, 23, 59, 59)),
    ):
        now = int(now_dt.replace(tzinfo=dt.timezone.utc).timestamp())
        cutoff = now - retain
        rr = run_prune(
            script,
            retain=retain,
            now=now,
            containers=[
                Ctr("expired", "s1", iso(cutoff - 1, ".5"), iso(cutoff - 90000)),
                Ctr("inside", "s1", iso(cutoff + 1, ".5"), iso(cutoff - 90000)),
            ],
            sandboxes={"s1": "NotReady"},
        )
        if rr.removed != {"expired"}:
            out.append(
                f"時間戳邊界（{label}，now={now_dt:%Y-%m-%d %H:%M:%S}Z）：只該移除 expired，實際移除 {sorted(rr.removed)}"
            )
    return out


def find_prune_script(container: dict[str, Any]) -> str | None:
    cmd = container.get("command") or []
    return cmd[-1] if len(cmd) >= 3 and cmd[0] == "sh" and cmd[1] == "-c" else None


# ── 主流程 ────────────────────────────────────────────────────────────────────


def main() -> int:
    docs = load_all_docs(str(REPO_ROOT / "infra" / "k8s"))
    prune = find_cronjob_container(docs, PRUNE_CRONJOB, PRUNE_CONTAINER)
    if prune is None:
        error(f"找不到唯一一份帶完整 container 規格的 CronJob/{PRUNE_CRONJOB}（container {PRUNE_CONTAINER}）")
        return 1
    raw = _env(prune, "RETAIN_SECONDS")
    script = find_prune_script(prune)
    if raw is None or not raw.isdigit() or script is None:
        error(f"CronJob/{PRUNE_CRONJOB} 缺 RETAIN_SECONDS（整數）env，或 command 不是 `sh -c <script>`")
        return 1
    retain = int(raw)
    if "RETAIN_SECONDS" not in script:
        error("腳本沒有使用 $RETAIN_SECONDS：視窗宣告了卻不生效")
        return 1

    floors = job_ttls(docs)
    reaper = find_cronjob_container(docs, REAPER_CRONJOB, "reaper")
    reaper_secs = _env(reaper, "STALE_THRESHOLD_SECONDS") if reaper else None
    if reaper_secs is None or not reaper_secs.isdigit():
        error(f"讀不到 CronJob/{REAPER_CRONJOB} 的 STALE_THRESHOLD_SECONDS；下限無從推導")
        return 1
    floors[f"CronJob/{REAPER_CRONJOB} STALE_THRESHOLD_SECONDS"] = int(reaper_secs)
    ceilings, problems = kubelet_max_gc_ages(REPO_ROOT)

    violations = problems + check_retention_bounds(retain, floors, ceilings)
    violations += check_behavior(script, retain)
    if violations:
        for v in violations:
            error(f"  ✗ {v}")
        error("見 infra/delivery/scripts/check-containerd-prune-retention.py 的 docstring 與該 CronJob 檔頭 2026-10-01 段落")
        return 1
    info(
        f"RETAIN_SECONDS={retain}：下限 {max(floors.values())}（{len(floors)} 項）、"
        f"上限 {min(ceilings.values())}（{len(ceilings)} 個節點設定），行為檢查通過 ✓"
    )
    return 0


def _selftest() -> int:
    retain = 172800

    # 上下限判定與邊界（<、> 為嚴格不等：恰等於下限／上限合法）。
    assert check_retention_bounds(retain, {"ttl": 86400, "reaper": 172800}, {"gc": 604800}) == []
    assert check_retention_bounds(retain, {"reaper": 172801}, {}), "低於下限必須被抓到"
    assert check_retention_bounds(retain, {}, {"gc": 172799}), "高於上限必須被抓到"
    assert parse_go_duration("168h") == 604800 and parse_go_duration("1h30m") == 5400
    assert parse_go_duration("2 days") is None and parse_go_duration("") is None, "認不得的寫法不能默默當成 0"

    docs = [
        {"kind": "Job", "metadata": {"name": "a"}, "spec": {"ttlSecondsAfterFinished": 3600}},
        {"kind": "CronJob", "metadata": {"name": "b"}, "spec": {"jobTemplate": {"spec": {"ttlSecondsAfterFinished": 86400}}}},
        {"kind": "CronJob", "metadata": {"name": "c"}, "spec": {"jobTemplate": {"spec": {}}}},
    ]
    assert job_ttls(docs) == {"Job/a": 3600, "CronJob/b": 86400}

    # 實跑檢查本身必須有牙齒：拿已知壞的版本餵進去，一定要被抓到；否則假 crictl 或比對邏輯
    # 靜默失效時，這支守門會永遠綠燈。
    docs = load_all_docs(str(REPO_ROOT / "infra" / "k8s"))
    container = find_cronjob_container(docs, PRUNE_CRONJOB, PRUNE_CONTAINER)
    assert container is not None, f"selftest 需要 CronJob/{PRUNE_CRONJOB} 的實際腳本"
    good = find_prune_script(container)
    assert good is not None
    assert check_behavior(good, retain) == [], "現行腳本必須通過行為檢查"

    # 2026-10-01 之前的版本：每輪清光所有 Exited container 與 NotReady sandbox。
    legacy = (
        'C="crictl --config /tmp/crictl.yaml"\n'
        'EXITED="$($C ps -a -q --state Exited)"\n'
        '[ -n "$EXITED" ] && $C rm $EXITED\n'
        'STALE="$($C pods -q --state NotReady)"\n'
        '[ -n "$STALE" ] && $C rmp $STALE\n'
    )
    legacy_violations = check_behavior(legacy, retain)
    assert any("fresh" in v for v in legacy_violations), "舊版（清光 Exited）必須被抓到"
    assert any("longrun" in v for v in legacy_violations), "舊版必須被抓到誤刪長跑 Job"

    def mutate(old: str, new: str) -> str:
        assert old in good, f"selftest 的變異點在腳本裡找不到（腳本被改寫了？）：{old!r}"
        return good.replace(old, new)

    only_created = mutate('EP=$(iso_epoch "$FIN") || EP=$(iso_epoch "$CRE")', 'EP=$(iso_epoch "$CRE")')
    assert any("longrun" in v for v in check_behavior(only_created, retain)), "只看 createdAt 必須被抓到"
    inverted = mutate('[ "$EP" -lt "$CUTOFF" ]', '[ "$EP" -gt "$CUTOFF" ]')
    assert check_behavior(inverted, retain), "比較方向反了必須被抓到"
    rmp_everything = mutate('[ -z "$($C ps -a -q --pod "$P")" ] || continue', ":")
    assert any("rmp" in v for v in check_behavior(rmp_everything, retain)), "對仍有 container 的 sandbox 下 rmp 必須被抓到"
    octal_trap = mutate("mo=${mo#0}; d=${d#0}; h=${h#0}; mi=${mi#0}; s=${s#0}", ":")
    assert check_behavior(octal_trap, retain), "不去前導零（八進位陷阱）必須被抓到"

    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    sys.exit(main())
