#!/usr/bin/env bash
# 手動觸發函釋軌 SKOS 回填 Job（generate_synonym_terms --source interpretation）。
#
# 部署含 skos_src_status 的映像之後：CronJob 每小時會自動撈
# synonym_src_status=produced 且尚未 skos_src_status 的函釋，不必帶 --reprocess。
# 本腳本用來不等下一個整點、或要 --reprocess-interpretations 重寫已有 SKOS 的 produced。
#
# 用法：
#   scripts/ops/run-manual-interpretation-skos-reprocess.sh [prod|staging] [--reprocess]
#
# kubectl 一律帶 --context（prod＝twcc-prod、staging＝envcite-staging，本機名稱不同時設 KUBE_CONTEXT）：
# current-context 是共用狀態。
#
# 範例：
#   scripts/ops/run-manual-interpretation-skos-reprocess.sh staging
#   scripts/ops/run-manual-interpretation-skos-reprocess.sh prod --reprocess

set -euo pipefail

ENV="staging"
REPROCESS=0
for arg in "$@"; do
  case "$arg" in
    prod|staging) ENV="$arg" ;;
    --reprocess) REPROCESS=1 ;;
    *)
      echo "ERROR: 未知參數 $arg" >&2
      echo "用法：$0 [prod|staging] [--reprocess]" >&2
      exit 1
      ;;
  esac
done

case "$ENV" in
  prod)    NS="chepb";         CTX="twcc-prod";       JOB="manual-interp-skos-prod" ;;
  staging) NS="chepb-staging"; CTX="envcite-staging"; JOB="manual-interp-skos-staging" ;;
  *)
    echo "ERROR: 環境只接受 prod 或 staging，收到：$ENV" >&2
    exit 1
    ;;
esac

CRONJOB=chepb-synonym-term-generation
CTX="${KUBE_CONTEXT:-$CTX}"
K() { kubectl --context "$CTX" "$@"; }
CMD=(python -m chepb.cli.generate_synonym_terms --source interpretation)
if [[ "$REPROCESS" -eq 1 ]]; then
  CMD+=(--reprocess-interpretations)
  JOB="${JOB}-reprocess"
fi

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
echo "cmd   : ${CMD[*]}"
echo ""

K delete job "$JOB" -n "$NS" --ignore-not-found --force --grace-period=0

python3 - "$CTX" "$NS" "$JOB" "$CRONJOB" "${CMD[@]}" <<'PY'
import json, subprocess, sys

ctx, ns, job, cronjob, *cmd = sys.argv[1:]
kubectl = ["kubectl", "--context", ctx]
raw = subprocess.check_output(
    [*kubectl, "create", "job", job, "-n", ns, f"--from=cronjob/{cronjob}", "--dry-run=client", "-o", "json"],
    text=True,
)
spec = json.loads(raw)
spec["spec"]["template"]["spec"]["containers"][0]["command"] = cmd
subprocess.run(
    [*kubectl, "apply", "-n", ns, "-f", "-"],
    input=json.dumps(spec),
    text=True,
    check=True,
)
PY

echo ""
echo "✓  ${NS}/${JOB} created"
echo "   kubectl --context ${CTX} logs -n ${NS} -l job-name=${JOB} -f"
