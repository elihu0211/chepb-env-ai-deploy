#!/usr/bin/env bash
# 不管增量水位，把全國法規整批重新同步一次，再接著同步環境部行政規則。
#
# 用法：
#   scripts/ops/run-force-sync-moj.sh <prod|staging>
#
# Job 由 chepb-legal-ontology-pipeline 建立、只換掉指令：映像、連線池、資源、標籤與環境變數都是該區現在的值，
# 不另外維護一份 Job 清單。保留 CronJob owner，由它的 history limit 回收（docs/decisions.md D15）。
#
# kubectl 一律帶 --context（prod＝twcc-prod、staging＝envcite-staging，本機名稱不同時設 KUBE_CONTEXT）：
# current-context 是共用狀態。需要 jq，以及對目標 namespace 的 create／delete Job 權限。

set -euo pipefail

case "${1:-}" in
  prod)    NS="chepb";         CTX="twcc-prod" ;;
  staging) NS="chepb-staging"; CTX="envcite-staging" ;;
  *)
    echo "用法：$0 <prod|staging>" >&2
    exit 1
    ;;
esac
CTX="${KUBE_CONTEXT:-$CTX}"
K() { kubectl --context "$CTX" -n "$NS" "$@"; }

JOB=chepb-force-sync-moj-laws
CMD='python -m chepb.cli.sync_moj_laws --force && python -m chepb.cli.sync_moenv_rules'

echo "==> force-sync-moj：context=$CTX namespace=$NS"
K delete job "$JOB" --ignore-not-found
K create job "$JOB" --from=cronjob/chepb-legal-ontology-pipeline --dry-run=client -o json \
  | jq --arg cmd "$CMD" '.spec.template.spec.containers[0].command = ["sh", "-c", $cmd]' \
  | K create -f -

echo "==> 已建立。看進度："
echo "    kubectl --context $CTX -n $NS logs -f job/$JOB"
