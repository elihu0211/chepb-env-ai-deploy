#!/usr/bin/env bash
# restore-prod.sh — Full stack restore / bootstrap for chepb environments.
#
# Usage:
#   ENVIRONMENT=staging bash scripts/ops/restore-prod.sh [--dry-run]
#   ENVIRONMENT=prod    bash scripts/ops/restore-prod.sh  # explicit prod
#
# Steps executed:
#   1. ArgoCD sync (chepb-<ENVIRONMENT>-apps or chepb-<ENVIRONMENT>-root)
#   2. Wait for all deployments Ready
#   3. Alembic upgrade heads (via kubectl exec)
#   4. Wait for Keycloak realm import job (config-cli 自動建立 chepb 系統帳號)
#   5. Trigger sync_moj_laws CronJob
#   6. Wait for sync_moj_laws Job completion
#   7. Smoke test (health endpoint)
#
# Prerequisites (run on server: ssh eli@<SERVER_IP>):
#   - kubectl configured for k3s cluster
#   - argocd CLI authenticated (argocd login ...)
#   - KC_ADMIN_PASSWORD set
#   - For prod: confirm with "yes" prompt (safety gate)
#
# This script is idempotent for staging. For prod use with caution.
set -euo pipefail

ENVIRONMENT="${ENVIRONMENT:-staging}"
DRY_RUN=false

# ── Colours ──────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BOLD='\033[1m'; NC='\033[0m'
info()    { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC} $*"; }
err_exit(){ echo -e "${RED}[ERROR]${NC} $*" >&2; exit 1; }
step()    { echo -e "\n${BOLD}══ Step $1: $2 ══${NC}"; }

# ── Parse args ───────────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=true; shift ;;
    --env)     ENVIRONMENT="$2"; shift 2 ;;
    *) echo "Unknown arg: $1" >&2; exit 1 ;;
  esac
done

$DRY_RUN && info "DRY RUN mode — kubectl/argocd commands will be printed only."

# ── Safety gate for prod ──────────────────────────────────────────────────────
if [[ "$ENVIRONMENT" == "prod" ]] && ! $DRY_RUN; then
  echo -e "${RED}WARNING: You are about to restore PRODUCTION (chepb namespace).${NC}"
  echo -e "This will run alembic migrations and restore Keycloak on the LIVE cluster."
  echo -n "Type 'yes I want to restore prod' to confirm: "
  read -r CONFIRM
  if [[ "$CONFIRM" != "yes I want to restore prod" ]]; then
    err_exit "Aborted."
  fi
fi

# ── Namespace / app name resolution ──────────────────────────────────────────
case "$ENVIRONMENT" in
  staging)
    NAMESPACE="chepb-staging"
    ARGOCD_APP="chepb-apps-staging"
    APP_HOST="chepb-staging.envkm.thu.edu.tw"
    BACKEND_DEPLOY="staging-backend"
    MOJ_CRONJOB_NAME="sync-moj-laws"  # adjust if staging has its own cronjob
    ;;
  prod)
    NAMESPACE="chepb"
    ARGOCD_APP="chepb-apps-prod"
    APP_HOST="chepb.envkm.thu.edu.tw"
    BACKEND_DEPLOY="chepb-backend"
    MOJ_CRONJOB_NAME="sync-moj-laws"
    ;;
  *) err_exit "Unknown ENVIRONMENT: $ENVIRONMENT (must be staging or prod)" ;;
esac

run() {
  if $DRY_RUN; then
    echo -e "${YELLOW}[DRY-RUN]${NC} $*"
  else
    "$@"
  fi
}

# ── Step 1: ArgoCD sync ───────────────────────────────────────────────────────
step 1 "ArgoCD sync: $ARGOCD_APP"
run argocd app sync "$ARGOCD_APP" --async
info "Sync initiated (async — pods will start shortly)."

# ── Step 2: Wait for deployments Ready ───────────────────────────────────────
step 2 "Wait for all Deployments Ready in $NAMESPACE"
run kubectl rollout status deployment -n "$NAMESPACE" --timeout=300s
info "All deployments Ready."

# ── Step 3: Alembic upgrade heads ────────────────────────────────────────────
step 3 "Alembic upgrade heads on $BACKEND_DEPLOY"
BACKEND_POD=$(kubectl get pod -n "$NAMESPACE" -l "app=$BACKEND_DEPLOY" \
  --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)

if [[ -z "$BACKEND_POD" ]] && ! $DRY_RUN; then
  err_exit "No Running $BACKEND_DEPLOY pod found in $NAMESPACE. Check ArgoCD sync."
fi

run kubectl exec -n "$NAMESPACE" "${BACKEND_POD:-<backend-pod>}" -- \
  alembic upgrade heads
info "Migration complete."

# ── Step 4: Wait for Keycloak realm import job ───────────────────────────────
step 4 "Wait for Keycloak realm import job in $NAMESPACE"
# The realm import job is the keycloak-config-cli job (PreSync hook)
# It completes before ArgoCD marks sync done; may already be done here.
KC_JOB=$(kubectl get job -n "$NAMESPACE" --no-headers 2>/dev/null \
  | grep -E "keycloak.*config|realm.*import" | awk '{print $1}' | head -1 || true)

if [[ -n "$KC_JOB" ]]; then
  run kubectl wait job/"$KC_JOB" -n "$NAMESPACE" \
    --for=condition=complete --timeout=120s
  info "Keycloak realm import job complete: $KC_JOB"
else
  warn "No Keycloak import job found — assuming already complete or not applicable."
fi

# ── Step 5: Trigger sync_moj_laws CronJob ────────────────────────────────────
step 5 "Trigger sync_moj_laws CronJob"
JOB_SUFFIX="$(date +%Y%m%d%H%M)"
run kubectl create job \
  --from="cronjob/$MOJ_CRONJOB_NAME" \
  "sync-moj-laws-dr-$JOB_SUFFIX" \
  -n "$NAMESPACE"
info "Job sync-moj-laws-dr-$JOB_SUFFIX created."

# ── Step 6: Wait for CronJob completion ──────────────────────────────────────
step 6 "Wait for sync_moj_laws job (timeout: 30m)"
run kubectl wait "job/sync-moj-laws-dr-$JOB_SUFFIX" \
  -n "$NAMESPACE" \
  --for=condition=complete \
  --timeout=1800s
info "sync_moj_laws complete."

# ── Step 7: Smoke test ───────────────────────────────────────────────────────
step 7 "Smoke test: GET https://$APP_HOST/health"
if $DRY_RUN; then
  echo -e "${YELLOW}[DRY-RUN]${NC} curl -sf https://$APP_HOST/health"
else
  HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" "https://$APP_HOST/health" || echo "000")
  if [[ "$HTTP_CODE" == "200" ]]; then
    info "Smoke test PASS (HTTP $HTTP_CODE)"
  else
    err_exit "Smoke test FAIL — GET https://$APP_HOST/health returned HTTP $HTTP_CODE"
  fi
fi

echo -e "\n${GREEN}${BOLD}╔══════════════════════════════════════╗${NC}"
echo -e "${GREEN}${BOLD}║  restore-prod.sh complete: $ENVIRONMENT  ║${NC}"
echo -e "${GREEN}${BOLD}╚══════════════════════════════════════╝${NC}"
