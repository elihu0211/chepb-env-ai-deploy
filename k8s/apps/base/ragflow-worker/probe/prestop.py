"""ragflow-worker 的 preStop：worker 正在處理任務就等它做完（最多 MAX_WAIT_S），再放行 SIGTERM。

與 liveness.py 同一份判準與心跳來源（見 statefulset.yaml 的 preStop 註解）。讀不到 Redis 就放行（fail-open）：
不能判斷就不該卡住 rollout。
"""

import json
import os
import sys
import time

from _resp import Client

MAX_WAIT_S = int(os.environ.get("CHEPB_PRESTOP_MAX_WAIT_S", "240"))
POLL_INTERVAL_S = float(os.environ.get("CHEPB_PRESTOP_POLL_S", "5"))
FRESH_S = 1800


def find_worker_pid():
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as f:
                cmdline = f.read()
        except OSError:
            continue
        if b"task_executor.py" in cmdline:
            return int(entry)
    return None


def cpu_ticks(pid):
    with open(f"/proc/{pid}/stat") as f:
        raw = f.read()
    fields = raw[raw.rfind(")") + 2 :].split()
    return int(fields[11]) + int(fields[12])


def wait_until_idle():
    deadline = time.time() + MAX_WAIT_S
    r = Client(
        host=os.environ.get("REDIS_HOST", "staging-valkey"),
        port=int(os.environ.get("REDIS_PORT", "6379")),
        db=1,
        password=os.environ["REDIS_PASSWORD"],
        timeout=5,
    )
    prev_ticks = None
    while time.time() < deadline:
        now = time.time()
        busy = False
        for name in r.smembers("TASKEXE"):
            entries = r.zrevrange_with_scores(name, 0, 0)
            if not entries or now - entries[0][1] > FRESH_S:
                continue
            payload = json.loads(entries[0][0])
            if payload.get("current"):
                busy = True
                break
        if not busy:
            pid = find_worker_pid()
            if pid is not None:
                try:
                    ticks_now = cpu_ticks(pid)
                    if prev_ticks is not None and ticks_now > prev_ticks:
                        busy = True
                    prev_ticks = ticks_now
                except OSError:
                    pass
        if not busy:
            break
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    try:
        wait_until_idle()
    except Exception:
        pass
    sys.exit(0)
