#!/usr/bin/env bash
# 叢集狀況速查：取代告警郵件的被動檢查入口。
#
# 用法：scripts/ops/check-cluster-status.sh <kubectl-context>
#
# 列出四項：
#   1. Alertmanager 目前 firing／pending 的告警，標出哪些真的會寄信（靜音、抑制、路由到 null 都不會）
#   2. 所有 namespace 失敗中的 Job
#   3. 未暫停的 CronJob 最後一次成功距今多久（最久的 8 個，超過 8 天標 ⚠）
#   4. Loki 過去 24h 各 app 的結構化 error 筆數（level="error"，不是字串比對）
#
# 純唯讀：只下 kubectl get／exec 讀 API，不改任何東西。
# kubectl 一律明確指定 --context，不依賴共用的 current-context。

set -uo pipefail

usage() {
  echo "用法：$0 <kubectl-context>" >&2
  echo "可用 kubectl context：$(kubectl config get-contexts -o name 2>/dev/null | tr '\n' ' ')" >&2
  exit 2
}

[[ $# -eq 1 && -n "$1" ]] || usage
CTX=$1
K=${KUBECTL:-kubectl}
AM=alertmanager-kube-prometheus-stack-alertmanager-0
LOKI=loki-stack-0
NOW=$(date +%s)

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

kc() { "$K" --context "$CTX" "$@"; }
hr() { printf '%s\n' "────────────────────────────────────────────────────────"; }

hr; printf '%s\n' "① 目前 firing / pending 的告警（含是否真的會寄信）"
kc exec -n monitoring "$AM" -c alertmanager -- \
  wget -qO- 'http://localhost:9093/api/v2/alerts/groups?silenced=true&inhibited=true&active=true' \
  > "$TMP/am.json" 2>/dev/null
python3 - "$TMP/am.json" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    print("  （取不到 Alertmanager）"); raise SystemExit
if not d:
    print("  （無告警）")
for g in d:
    rec = g["receiver"]["name"]
    for a in g["alerts"]:
        l = a["labels"]; st = a["status"]
        tgt = l.get("job_name") or l.get("cronjob") or l.get("dataset") or l.get("pod") or l.get("job") or "-"
        if st.get("silencedBy"): mark = "靜音中"
        elif st.get("inhibitedBy"): mark = "被抑制"
        elif rec == "null": mark = "路由到 null"
        else: mark = "★會寄信"
        print(f"  [{l.get('severity', '?'):8}] {l.get('alertname', ''):32}{tgt[:34]:36}{mark}")
PY

hr; printf '%s\n' "② 失敗中的 Job（所有 namespace）"
FAILED=$(kc get jobs -A --no-headers 2>/dev/null | awk '$3=="Failed"{printf "  %-16s %-46s %s\n",$1,$2,$4}')
if [[ -n "$FAILED" ]]; then printf '%s\n' "$FAILED"; else printf '%s\n' "  （無失敗 Job）"; fi

hr; printf '%s\n' "③ 稽核 / 排程 CronJob 最後一次成功（超過 8 天標記）"
kc get cronjob -A -o json > "$TMP/cj.json" 2>/dev/null
python3 - "$TMP/cj.json" <<'PY'
import json, sys, datetime
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    print("  （取不到 CronJob）"); raise SystemExit
now = datetime.datetime.now(datetime.timezone.utc); rows = []
for i in d["items"]:
    if i["spec"].get("suspend"):
        continue
    n = i["metadata"]["name"]
    ls = i.get("status", {}).get("lastSuccessfulTime")
    if not ls:
        rows.append((999999, n, "從未成功")); continue
    age = (now - datetime.datetime.fromisoformat(ls.replace("Z", "+00:00"))).total_seconds() / 3600
    rows.append((age, n, f"{age:.1f}h 前"))
for age, n, txt in sorted(rows, reverse=True)[:8]:
    flag = "  ⚠" if age > 192 else ""
    print(f"  {n:46}{txt}{flag}")
PY

hr; printf '%s\n' "④ 過去 24h 結構化 error（level=error，非字串比對）"
enc() { python3 -c "import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1]))" "$1"; }
# 兩區 namespace 都查：只寫 chepb-staging 時，正式區（chepb）的 error 在這裡永遠隱形。
Q='sum by (app) (count_over_time({namespace=~"chepb|chepb-staging"} | json | level="error" [24h]))'
kc exec -n loki-stack "$LOKI" -c loki-sc-rules -- \
  wget -qO- "http://localhost:3100/loki/api/v1/query?query=$(enc "$Q")&time=${NOW}" \
  > "$TMP/loki.json" 2>/dev/null
python3 - "$TMP/loki.json" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    print("  （取不到 Loki）"); raise SystemExit
if d.get("status") != "success":
    print("  查詢失敗：", str(d)[:120]); raise SystemExit
res = d["data"]["result"]
if not res:
    print("  （過去 24h 無 level=error 記錄）")
for r in sorted(res, key=lambda x: -float(x["value"][1])):
    print(f"  {r['metric'].get('app', '?'):34}{r['value'][1]} 筆")
PY
hr
cat <<EOF
看某個 app 的實際錯誤內容：
  Q='{namespace="chepb-staging", app="chepb-backend"} | json | level="error"'
  kubectl --context $CTX exec -n loki-stack $LOKI -c loki-sc-rules -- \\
    wget -qO- "http://localhost:3100/loki/api/v1/query_range?query=\$(urlencode "\$Q")&start=\$((\$(date +%s)-86400))000000000&end=\$(date +%s)000000000&limit=20&direction=backward"
EOF
