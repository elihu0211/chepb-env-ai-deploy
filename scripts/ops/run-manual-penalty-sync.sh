#!/usr/bin/env bash
# 手動觸發 MOENV 裁罰案件同步+豐富 Job。
#
# 映像自動從叢集中的 CronJob 取得，反映 ArgoCD kustomize overlay 目前部署的 tag。
#
# 用法：
#   scripts/ops/run-manual-penalty-sync.sh <kubectl-context> [namespace]
#   例：scripts/ops/run-manual-penalty-sync.sh twcc-prod
#
# context 必填：kubectl 的 current-context 是共用狀態，其他 session 會靜默切走，
# 不帶 --context 可能把 Job 建到別的叢集。namespace 預設 chepb（正式區）。
#
# 每次執行都是完整的鏡像同步（沒有 --since／增量模式）：全量掃描上游、只寫有變動的列、
# 移除上游已不存在的列、最後與上游對帳，之後接著 --enrich。command 與 CronJob 完全相同，
# 所以直接 --from=cronjob。一次全量約 860 次，與該區當日排程共用同一把每日 5000 次的金鑰。
# 正式區排程佔台北 1 日 23:00–2 日 07:00、16 日 23:00–17 日 07:00；測試區佔
# 8 日 23:00–9 日 07:00、23 日 23:00–24 日 07:00。不要在另一區的這段時間再手動全量。

set -euo pipefail

if [[ $# -lt 1 || -z "$1" ]]; then
  echo "用法：$0 <kubectl-context> [namespace]" >&2
  echo "可用 context：$(kubectl config get-contexts -o name | tr '\n' ' ')" >&2
  exit 2
fi
CTX=$1
NS=${2:-chepb}
CRONJOB=chepb-sync-moenv-penalty-cases
JOB=manual-resync-penalty-restart

IMAGE=$(kubectl --context "$CTX" get cronjob "$CRONJOB" -n "$NS" \
  -o jsonpath='{.spec.jobTemplate.spec.template.spec.containers[0].image}')

if [[ -z "$IMAGE" ]]; then
  echo "ERROR: CronJob ${CRONJOB} not found or has no image. Is ArgoCD synced?" >&2
  exit 1
fi

echo "context: ${CTX}"
echo "image : ${IMAGE}"
echo "job   : ${JOB}"
echo "ns    : ${NS}"
echo ""

# 刪除舊 Job（若存在）
kubectl --context "$CTX" delete job "$JOB" -n "$NS" --ignore-not-found --force --grace-period=0

# 手動建立的一次性 Job 一律帶 ttlSecondsAfterFinished：沒有它，完成的 Job／pod 會永久釘住映像、
# 佔住節點磁碟（2026-08-28 正式區事故）。`kubectl --context "$CTX" create job --from` 不支援直接帶 ttl，
# 所以先 dry-run 產出 manifest 補上欄位再 apply。
kubectl --context "$CTX" create job "$JOB" -n "$NS" --from=cronjob/"$CRONJOB" \
  --dry-run=client -o json \
  | jq '.spec.ttlSecondsAfterFinished = 86400' \
  | kubectl --context "$CTX" apply -f -

echo ""
echo "✓  ${JOB} created"
echo "   kubectl --context ${CTX} logs -n ${NS} -l job-name=${JOB} -f"
