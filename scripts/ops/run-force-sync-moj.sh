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
#   - kubectl 已設定 kubeconfig 指向目標 cluster（<SERVER_IP>:6443）
#   - 對目標 namespace 具有 create/delete Job 權限

set -euo pipefail

ENV="${1:?Usage: $0 <prod|staging> <backend-image-tag>}"
IMAGE_TAG="${2:?Usage: $0 <prod|staging> <backend-image-tag>}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
JOB_MANIFEST="$SCRIPT_DIR/job-force-sync-moj.yaml"

case "$ENV" in
  prod)
    NAMESPACE="chepb"
    DB_SECRET="chepb-postgres-app"
    # prod 的 backend 映像要到 docs/cutover-github.md 階段 E 才搬到 ghcr.io；之後只留 ghcr.io 那一行。
    REGISTRY="registry.gitlab.com/thuaisse-lab/chepb-1150011621/backend"
    ;;
  staging)
    NAMESPACE="chepb-staging"
    DB_SECRET="chepb-postgres-app"
    REGISTRY="ghcr.io/kmenv/chepb-env-ai/backend"
    ;;
  *)
    echo "ERROR: ENV must be 'prod' or 'staging', got: $ENV" >&2
    exit 1
    ;;
esac

echo "==> force-sync-moj: env=$ENV namespace=$NAMESPACE image=$REGISTRY:$IMAGE_TAG"

# 刪除先前殘留的同名 Job（若有）
kubectl delete job -n "$NAMESPACE" chepb-force-sync-moj-laws --ignore-not-found

# 替換 placeholder 並 apply
sed \
  -e "s|BACKEND_IMAGE_PLACEHOLDER|$REGISTRY:$IMAGE_TAG|g" \
  -e "s|DB_SECRET_PLACEHOLDER|$DB_SECRET|g" \
  "$JOB_MANIFEST" \
  | kubectl apply -n "$NAMESPACE" -f -

echo "==> Job started. 監看 logs："
echo "    kubectl logs -n $NAMESPACE -l app=chepb-sync-moj-laws -f"
echo ""

kubectl wait -n "$NAMESPACE" \
  --for=condition=complete \
  --timeout=3600s \
  job/chepb-force-sync-moj-laws

echo "==> force-sync-moj 完成。清理 Job："
kubectl delete job -n "$NAMESPACE" chepb-force-sync-moj-laws
