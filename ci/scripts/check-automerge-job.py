#!/usr/bin/env python3
"""
check-automerge-job.py

`ci.yml` 的 `automerge` job 守門：`main` 沒有必要檢查，合併全靠這段 shell，拿假的 gh 實跑它。

兩種壞法都不會讓任何東西變紅：
  - 以事件 payload 的標籤決定跑不跑：`gh pr create --label` 先建 PR、再加標籤，opened 的 payload
    可能沒有它，job 被略過，PR 全綠卻停著（#136）。
  - 不看即時標籤：沒帶 `automerge` 的 PR 被合併。

需要 bash、jq、pyyaml。

Usage:
  python3 ci/scripts/check-automerge-job.py [path/to/ci.yml]

Exit 0 通過，1 有違規。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from _paths import REPO_ROOT

SCRIPT_NAME = "check-automerge-job"
DEFAULT_CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"

# pr view 把 FAKE_PR 餵給呼叫端的 --jq 運算式（最後一個參數）；寫入類呼叫只記下來。
FAKE_GH = """#!/usr/bin/env bash
case "$1 $2" in
  "pr view") jq -r "${@: -1}" <<<"$FAKE_PR" ;;
  "pr merge" | "api -X") echo "$*" >>"$CALLS" ;;
  *) echo "假的 gh 不認得：$*" >&2; exit 2 ;;
esac
"""

# (情境, PR 狀態, 執行當下的標籤, 應不應該合併)
CASES = (
    ("帶 automerge 標籤", "OPEN", ["automerge"], True),
    ("沒帶標籤", "OPEN", [], False),
    ("只帶別的標籤", "OPEN", ["dependencies"], False),
    ("已經合併", "MERGED", ["automerge"], False),
)


def merge_calls(script: str, state: str, labels: list[str]) -> tuple[int, list[str], str]:
    with tempfile.TemporaryDirectory() as tmp:
        gh = Path(tmp) / "gh"
        gh.write_text(FAKE_GH, encoding="utf-8")
        gh.chmod(0o755)
        calls = Path(tmp) / "calls"
        calls.touch()
        env = {
            "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}",
            "CALLS": str(calls),
            "FAKE_PR": json.dumps({"state": state, "labels": [{"name": n} for n in labels]}),
            "GH_REPO": "owner/repo",
            "PR": "https://example.invalid/pull/1",
            "SHA": "0123abc",
            "HEAD_REF": "topic",
            "HEAD_REPO": "owner/repo",
        }
        # GitHub 對沒指定 shell 的 run: 用 `bash -e`。
        proc = subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True)
        merges = [c for c in calls.read_text(encoding="utf-8").splitlines() if c.startswith("pr merge ")]
        return proc.returncode, merges, proc.stdout + proc.stderr


def main(argv: list[str]) -> int:
    path = Path(argv[0]) if argv else DEFAULT_CI
    job = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["automerge"]
    errs: list[str] = []

    if "labels" in str(job.get("if", "")):
        errs.append("job 的 if 讀事件 payload 的標籤；標籤要在步驟裡讀 PR 的即時值")

    script = job["steps"][-1]["run"]
    for name, state, labels, should_merge in CASES:
        code, merges, output = merge_calls(script, state, labels)
        if code != 0:
            errs.append(f"{name}：步驟以 {code} 結束\n{output.rstrip()}")
        elif bool(merges) != should_merge:
            errs.append(f"{name}：{'應合併卻沒有' if should_merge else '不該合併卻合併了'}")
        elif should_merge and "--match-head-commit 0123abc" not in merges[0]:
            errs.append(f"{name}：合併沒帶 --match-head-commit（{merges[0]}）")

    for e in errs:
        print(f"[{SCRIPT_NAME}] ✗ {e}", file=sys.stderr)
    if not errs:
        print(f"[{SCRIPT_NAME}] ✓ 只合併執行當下帶 automerge 標籤的 PR")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
