#!/usr/bin/env bash
# chepb 叢集狀況速查：一次看完告警、失敗 Job、CronJob 最後成功時間與過去 24 小時的 error 日誌。
#
# 為什麼需要：告警信只涵蓋 Alertmanager 路由會寄出的那部分（有的路由進 null、有的被靜音或抑制），
# 「沒收到信」不代表沒事。這支是不靠信件的主動檢查入口，第 1 項會標出每個告警到底會不會寄信。
#
# 用法：
#   scripts/ops/chepb-check.sh                    # 預設 context envcite-staging（測試區）
#   scripts/ops/chepb-check.sh <kubectl-context>  # 例：正式區 twcc-prod
# 環境變數 KUBECTL 可指定 kubectl 執行檔（預設 PATH 上的 kubectl）。
#
# 檢查項目：
#   1. Alertmanager 目前 active 的告警，含是否會寄信（靜音中、被抑制、路由到 null、會寄信）
#   2. 失敗中的 Job（所有 namespace，依 Failed condition 判定）
#   3. 未暫停的 CronJob 依最後一次成功排序，列最久的 8 個；超過 8 天或從未成功標 ⚠
#   4. Loki 過去 24 小時結構化日誌 level=error 的筆數，依 app 加總（chepb 與 chepb-staging 兩個 namespace 都查）
#
# 純唯讀：只下 kubectl get，以及 kubectl exec 進 Alertmanager／Loki 的 pod 用 wget 讀 localhost API。
# exit code：0 四項都讀到資料（有沒有告警、失敗要看輸出判讀）；1 至少一項取不到資料；2 用法錯誤。
# kubectl 一律帶 --context，不依賴共用的 current-context。

set -euo pipefail

KUBECTL=${KUBECTL:-kubectl}

usage() {
  echo "用法：$0 [kubectl-context]（預設 envcite-staging）" >&2
  echo "可用 kubectl context：$("$KUBECTL" config get-contexts -o name 2>/dev/null | tr '\n' ' ')" >&2
  exit 2
}

[[ $# -le 1 ]] || usage
case "${1:-}" in
  -*) usage ;;
esac
CTX=${1:-envcite-staging}

AM_NS=monitoring
AM_POD=alertmanager-kube-prometheus-stack-alertmanager-0
AM_CONTAINER=alertmanager
LOKI_NS=loki-stack
LOKI_POD=loki-stack-0
# 借同 pod 的 sidecar（有 wget）打 localhost:3100。
LOKI_CONTAINER=loki-sc-rules
# 正式區 namespace 是 chepb、測試區是 chepb-staging。只寫其中一個時，另一區的 error 在這裡會隱形。
LOKI_NAMESPACES='chepb|chepb-staging'

kc() { "$KUBECTL" --context "$CTX" "$@"; }

TMP=$(mktemp -d "${TMPDIR:-/tmp}/chepb-check.XXXXXX")
trap 'rm -rf "$TMP"' EXIT

unreadable=0
hr() { echo "────────────────────────────────────────────────────────"; }

echo "context: $CTX"

hr
echo "① 目前 active 的告警（含是否會寄信）"
kc exec -n "$AM_NS" "$AM_POD" -c "$AM_CONTAINER" -- \
  wget -qO- 'http://localhost:9093/api/v2/alerts/groups?silenced=true&inhibited=true&active=true' \
  >"$TMP/am.json" || true
python3 - "$TMP/am.json" <<'PY' || unreadable=1
import json, sys

try:
    groups = json.load(open(sys.argv[1]))
except Exception:
    print("  （取不到 Alertmanager）")
    sys.exit(1)
if not any(g["alerts"] for g in groups):
    print("  （無告警）")
for g in groups:
    receiver = g["receiver"]["name"]
    for a in g["alerts"]:
        labels, status = a["labels"], a["status"]
        target = (
            labels.get("job_name") or labels.get("cronjob") or labels.get("dataset")
            or labels.get("pod") or labels.get("job") or "-"
        )
        if status.get("silencedBy"):
            mark = "靜音中"
        elif status.get("inhibitedBy"):
            mark = "被抑制"
        elif receiver == "null":
            mark = "路由到 null"
        else:
            mark = "★會寄信"
        print(f"  [{labels.get('severity', '?'):8}] {labels.get('alertname', ''):32}{target[:34]:36}{mark}")
PY

hr
echo "② 失敗中的 Job（所有 namespace）"
kc get jobs -A -o json >"$TMP/jobs.json" || true
python3 - "$TMP/jobs.json" <<'PY' || unreadable=1
import json, sys

try:
    items = json.load(open(sys.argv[1]))["items"]
except Exception:
    print("  （取不到 Job）")
    sys.exit(1)
rows = []
for job in items:
    for c in job.get("status", {}).get("conditions") or []:
        if c.get("type") == "Failed" and c.get("status") == "True":
            meta = job["metadata"]
            rows.append((c.get("lastTransitionTime", ""), meta["namespace"], meta["name"], c.get("reason", "")))
if not rows:
    print("  （無失敗 Job）")
for when, ns, name, reason in sorted(rows, reverse=True):
    print(f"  {ns:16} {name:46} {reason:24} {when}")
PY

hr
echo "③ CronJob 最後一次成功（未暫停者，最久的 8 個；超過 8 天標 ⚠）"
kc get cronjob -A -o json >"$TMP/cj.json" || true
python3 - "$TMP/cj.json" <<'PY' || unreadable=1
import datetime, json, sys

STALE_HOURS = 8 * 24
try:
    items = json.load(open(sys.argv[1]))["items"]
except Exception:
    print("  （取不到 CronJob）")
    sys.exit(1)
now = datetime.datetime.now(datetime.timezone.utc)
rows = []
for cj in items:
    if cj["spec"].get("suspend"):
        continue
    name = cj["metadata"]["name"]
    last = cj.get("status", {}).get("lastSuccessfulTime")
    if not last:
        rows.append((float("inf"), name, "從未成功"))
        continue
    age = (now - datetime.datetime.fromisoformat(last.replace("Z", "+00:00"))).total_seconds() / 3600
    rows.append((age, name, f"{age:.1f}h 前"))
for age, name, text in sorted(rows, reverse=True)[:8]:
    flag = "  ⚠" if age > STALE_HOURS else ""
    print(f"  {name:46}{text}{flag}")
PY

hr
echo "④ 過去 24h 結構化 error（level=error，非字串比對）"
QUERY="sum by (app) (count_over_time({namespace=~\"$LOKI_NAMESPACES\"} | json | level=\"error\" [24h]))"
ENCODED=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$QUERY")
kc exec -n "$LOKI_NS" "$LOKI_POD" -c "$LOKI_CONTAINER" -- \
  wget -qO- "http://localhost:3100/loki/api/v1/query?query=${ENCODED}&time=$(date +%s)" \
  >"$TMP/loki.json" || true
python3 - "$TMP/loki.json" <<'PY' || unreadable=1
import json, sys

try:
    d = json.load(open(sys.argv[1]))
except Exception:
    print("  （取不到 Loki）")
    sys.exit(1)
if d.get("status") != "success":
    print("  查詢失敗：", str(d)[:120])
    sys.exit(1)
result = d["data"]["result"]
if not result:
    print("  （過去 24h 無 level=error 記錄）")
for r in sorted(result, key=lambda x: -float(x["value"][1])):
    print(f"  {r['metric'].get('app', '?'):34}{r['value'][1]} 筆")
PY

hr
cat <<EOF
看某個 app 的實際錯誤內容（app 換成上面列出的名稱）：
  Q='{namespace=~"$LOKI_NAMESPACES", app="chepb-backend"} | json | level="error"'
  $KUBECTL --context $CTX exec -n $LOKI_NS $LOKI_POD -c $LOKI_CONTAINER -- \\
    wget -qO- "http://localhost:3100/loki/api/v1/query_range?since=24h&limit=20&direction=backward&query=\$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "\$Q")"
EOF

if ((unreadable)); then
  echo "至少一項取不到資料（見上方「取不到」與 kubectl 的錯誤訊息）。" >&2
  exit 1
fi
