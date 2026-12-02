#!/usr/bin/env bash
set -euo pipefail

# 由 <env> 的 SOPS 來源檔重新封裝 chepb-app-secret／litellm-api-key-secret，有變更就 commit 回 main。
# 由 .github/workflows/reseal-secrets.yml 在 .env.<env>.enc 比封裝結果新時呼叫；commit 以 CI App 的權杖推送
# （ci/release/ci-git-auth.sh）。封裝用的公鑰憑證見 scripts/ops/reseal-secrets.sh
# （prod 由 secret SEALED_SECRETS_CERT_PROD 寫成檔案後以路徑提供）。
ENV_NAME="${1:?Usage: $0 <staging|prod>}"
if [[ -z "${SOPS_AGE_KEY:-}" ]]; then
  echo "ERROR: SOPS_AGE_KEY not set。" >&2
  echo "倉庫 Settings → Secrets and variables → Actions 需新增 secret SOPS_AGE_KEY，" >&2
  echo "內容為本機 ~/.config/sops/age/chepb-secrets.txt 的 age 私鑰全文。" >&2
  exit 1
fi
KEY_FILE="$(mktemp)"
trap 'rm -f "$KEY_FILE"' EXIT
printf '%s\n' "$SOPS_AGE_KEY" > "$KEY_FILE"
export SOPS_AGE_KEY_FILE="$KEY_FILE"

bash scripts/ops/reseal-secrets.sh "$ENV_NAME"

GENERATED=(
  "apps/overlays/${ENV_NAME}/sealed-secrets/chepb-app-secret.yaml"
  "apps/overlays/${ENV_NAME}/sealed-secrets/litellm-api-key-secret.yaml"
)
if git diff --exit-code -- "${GENERATED[@]}"; then
  echo "chepb-app-secret 已是最新，無需 commit。"
else
  git add "${GENERATED[@]}"
  git commit -m "ci: reseal ${ENV_NAME} chepb-app-secret from SOPS source"
  # main 隨時會被 Image Updater 推進；封裝只動這兩個檔，rebase 不會衝突。
  for attempt in 1 2 3; do
    git push origin HEAD:main && exit 0
    echo "push 被拒（第 ${attempt}/3 次），rebase 後重試"
    git pull --rebase origin main
  done
  echo "ERROR: 三次都推不上 main" >&2
  exit 1
fi
