#!/usr/bin/env bash
# 觸發一次全量 MOJ 法規重新索引（force-sync）。
# 取代舊的 ArgoCD Application chepb-ops-force-sync-{prod,staging} 方式。
#
# 用法：
#   ./scripts/ops/run-force-sync-moj.sh prod  <backend-image-tag>
#   ./scripts/ops/run-force-sync-moj.sh staging <backend-image-tag>
#
# 範例（image tag 從 prod overlay kustomization.yaml 取）：
#   ./scripts/ops/run-force-sync-moj.sh prod bk-abc1234def56
#
# 需求：
#   - kubeconfig 內有目標叢集的 context：prod＝twcc-prod、staging＝envcite-staging（本機名稱不同時設
#     KUBE_CONTEXT）。kubectl 一律帶 --context，不依賴共用的 current-context。
#   - 對目標 namespace 具有 create/delete Job 權限

set -euo pipefail

ENV="${1:?Usage: $0 <prod|staging> <backend-image-tag>}"
IMAGE_TAG="${2:?Usage: $0 <prod|staging> <backend-image-tag>}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
JOB_MANIFEST="$SCRIPT_DIR/job-force-sync-moj.yaml"

case "$ENV" in
  prod)
    NAMESPACE="chepb"
    CTX="twcc-prod"
    DB_SECRET="chepb-postgres-app"
    REGISTRY="ghcr.io/kmenv/chepb-env-ai/backend"
    ;;
  staging)
    NAMESPACE="chepb-staging"
    CTX="envcite-staging"
    DB_SECRET="chepb-postgres-app"
    REGISTRY="ghcr.io/kmenv/chepb-env-ai/backend"
    ;;
  *)
    echo "ERROR: ENV must be 'prod' or 'staging', got: $ENV" >&2
    exit 1
    ;;
esac

CTX="${KUBE_CONTEXT:-$CTX}"
K() { kubectl --context "$CTX" "$@"; }

echo "==> force-sync-moj: env=$ENV context=$CTX namespace=$NAMESPACE image=$REGISTRY:$IMAGE_TAG"

# 刪除先前殘留的同名 Job（若有）
K delete job -n "$NAMESPACE" chepb-force-sync-moj-laws --ignore-not-found

# 替換 placeholder 並 apply
sed \
  -e "s|BACKEND_IMAGE_PLACEHOLDER|$REGISTRY:$IMAGE_TAG|g" \
  -e "s|DB_SECRET_PLACEHOLDER|$DB_SECRET|g" \
  "$JOB_MANIFEST" \
  | K apply -n "$NAMESPACE" -f -

echo "==> Job started. 監看 logs："
echo "    kubectl --context $CTX logs -n $NAMESPACE -l app=chepb-sync-moj-laws -f"
echo ""

K wait -n "$NAMESPACE" \
  --for=condition=complete \
  --timeout=3600s \
  job/chepb-force-sync-moj-laws

echo "==> force-sync-moj 完成。清理 Job："
K delete job -n "$NAMESPACE" chepb-force-sync-moj-laws
