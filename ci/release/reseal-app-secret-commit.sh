#!/usr/bin/env bash
set -euo pipefail

# 由 staging 的 SOPS 來源檔重新封裝 chepb-app-secret／litellm-api-key-secret，有變更就 commit 回 main。
# 由 .gitlab-ci.yml 的 reseal-staging-secret 在 .env.staging.enc 變更時呼叫。prod 的叢集在 CI 連不到
# （reseal-secrets.sh 檔頭），只能在有 twcc-prod context 的機器手動重新封裝。
if [[ -z "${SOPS_AGE_KEY:-}" ]]; then
  echo "ERROR: SOPS_AGE_KEY not set。" >&2
  echo "GitLab 專案設定 → CI/CD → Variables 需新增 protected+masked 變數 SOPS_AGE_KEY，" >&2
  echo "內容為本機 ~/.config/sops/age/chepb-secrets.txt 的 age 私鑰全文。" >&2
  exit 1
fi
KEY_FILE="$(mktemp)"
trap 'rm -f "$KEY_FILE"' EXIT
printf '%s\n' "$SOPS_AGE_KEY" > "$KEY_FILE"
export SOPS_AGE_KEY_FILE="$KEY_FILE"

bash scripts/ops/reseal-secrets.sh staging

GENERATED=(
  apps/overlays/staging/sealed-secrets/chepb-app-secret.yaml
  apps/overlays/staging/sealed-secrets/litellm-api-key-secret.yaml
)
if git diff --exit-code -- "${GENERATED[@]}"; then
  echo "chepb-app-secret 已是最新，無需 commit。"
else
  git add "${GENERATED[@]}"
  git commit -m "ci: reseal staging chepb-app-secret from SOPS source"
  git push origin "HEAD:${CI_COMMIT_REF_NAME}"
fi
