"""ragflow-worker 存活探針（livenessProbe）：心跳新鮮，或 worker 行程的 CPU time 還在漲，才算活著。

設計背景與數字見 statefulset.yaml 的 livenessProbe 註解（2026-07-28 事故、GIL 餓死心跳、1800s 門檻）。
本檔只負責「怎麼便宜地判斷」：不 import 重量級套件（見 _resp.py），探針自己的 CPU 成本要小到在 CFS 節流下
也能在逾時內跑完。判準與先前內嵌的版本完全相同。
"""

import json
import os
import sys
import time

from _resp import Client

STATE_PATH = os.environ.get("CHEPB_LIVENESS_STATE_PATH", "/tmp/.chepb_liveness_cpu_state.json")
FRESH_S = 1800
# 以 cmdline 片段找 worker 行程。預設是 RAGFlow 的 task_executor.py；測試以環境變數換成每個測試獨有的標記，
# 否則 xdist 並行時，別的測試留下的假 worker 也會被掃到（命中的行程不是這個測試啟動的那個）。
WORKER_MARKER = os.environ.get("CHEPB_LIVENESS_WORKER_MARKER", "task_executor.py").encode()


def find_worker_pid():
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as f:
                cmdline = f.read()
        except OSError:
            continue
        if WORKER_MARKER in cmdline:
            return int(entry)
    return None


def cpu_ticks(pid):
    with open(f"/proc/{pid}/stat") as f:
        raw = f.read()
    # comm 欄位可能含空白/括號，從最後一個 ')' 之後切才安全
    fields = raw[raw.rfind(")") + 2 :].split()
    return int(fields[11]) + int(fields[12])  # utime + stime


def main():
    now = time.time()
    r = Client(
        host=os.environ.get("REDIS_HOST", "staging-valkey"),
        port=int(os.environ.get("REDIS_PORT", "6379")),
        db=1,
        password=os.environ["REDIS_PASSWORD"],
    )
    for name in r.smembers("TASKEXE"):
        entries = r.zrevrange_with_scores(name, 0, 0)
        if entries and (now - entries[0][1]) < FRESH_S:
            return 0

    pid = find_worker_pid()
    if pid is None:
        return 1
    try:
        ticks_now = cpu_ticks(pid)
    except OSError:
        return 1

    prev = None
    try:
        with open(STATE_PATH) as f:
            prev = json.load(f)
    except (OSError, ValueError):
        pass
    with open(STATE_PATH, "w") as f:
        json.dump({"pid": pid, "ticks": ticks_now}, f)

    if prev is None or prev.get("pid") != pid:
        return 0  # 沒有可比對的基準，先給過一輪
    return 0 if ticks_now > prev.get("ticks", 0) else 1


if __name__ == "__main__":
    sys.exit(main())
