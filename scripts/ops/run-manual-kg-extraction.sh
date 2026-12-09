#!/usr/bin/env bash
# 手動觸發 KG 抽取 Job（cites → concept → interpretation 三相）。
#
# 映像從叢集中的 CronJob 取得（`--from=cronjob/` 繼承完整 pod spec），
# securityContext / volumes / env / NP labels 全部對齊，不需手動指定。
#
# 用法：
#   scripts/ops/run-manual-kg-extraction.sh <prod|staging> [job-name]
#
# kubectl 一律帶 --context（prod＝twcc-prod、staging＝envcite-staging，本機名稱不同時設 KUBE_CONTEXT）：
# current-context 是共用狀態。環境必填，省略不會落到任何一區。
#
# 範例：
#   scripts/ops/run-manual-kg-extraction.sh prod           # prod，名稱 manual-interp-kg-restart
#   scripts/ops/run-manual-kg-extraction.sh staging        # staging，名稱 manual-interp-kg-staging
#   scripts/ops/run-manual-kg-extraction.sh prod my-job    # prod，自訂名稱
#   scripts/ops/run-manual-kg-extraction.sh staging my-job # staging，自訂名稱
#
# 行為：
#   1. 讀取指定環境的 chepb-kg-extraction CronJob 目前映像（含 hash tag）
#   2. 刪除同名舊 Job（若存在）
#   3. --from=cronjob/ 繼承完整 pod spec：NP labels、volumes、env、command、securityContext

set -euo pipefail

ENV="${1:-}"
case "$ENV" in
  prod)    NS="chepb";         CTX="twcc-prod";       DEFAULT_JOB="manual-interp-kg-restart" ;;
  staging) NS="chepb-staging"; CTX="envcite-staging"; DEFAULT_JOB="manual-interp-kg-staging" ;;
  *)
    echo "ERROR: 第一個參數只接受 prod 或 staging，收到：${ENV:-（空）}" >&2
    echo "用法：$0 <prod|staging> [job-name]" >&2
    exit 1
    ;;
esac

JOB="${2:-$DEFAULT_JOB}"
CRONJOB=chepb-kg-extraction
CTX="${KUBE_CONTEXT:-$CTX}"
K() { kubectl --context "$CTX" "$@"; }

IMAGE=$(K get cronjob "$CRONJOB" -n "$NS" \
  -o jsonpath='{.spec.jobTemplate.spec.template.spec.containers[0].image}')

if [[ -z "$IMAGE" ]]; then
  echo "ERROR: CronJob ${NS}/${CRONJOB} not found or has no image. Is ArgoCD synced?" >&2
  exit 1
fi

echo "env   : ${ENV}"
echo "ctx   : ${CTX}"
echo "ns    : ${NS}"
echo "image : ${IMAGE}"
echo "job   : ${JOB}"
echo ""

# 刪除舊 Job（若存在）。--force --grace-period=0 立即終止舊 pod，
# 避免同名 Job 已存在而 create 失敗。
K delete job "$JOB" -n "$NS" --ignore-not-found --force --grace-period=0

# --from=cronjob/ 繼承整份 pod spec：securityContext / volumes / env / NP labels 全部對齊，
# 不需手動維護 YAML，永不出現 PodSecurity restricted 拒絕。
K create job "$JOB" -n "$NS" --from=cronjob/"$CRONJOB"
echo ""
echo "✓  ${NS}/${JOB} created"
echo "   kubectl --context ${CTX} logs -n ${NS} -l job-name=${JOB} -f"
