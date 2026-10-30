#!/usr/bin/env bash
set -euo pipefail

# 從 SOPS Source 解密並重新產生 SealedSecret YAML 與 Push Commit
if [[ -z "${SOPS_AGE_KEY:-}" ]]; then
  echo "ERROR: SOPS_AGE_KEY not set。" >&2
  echo "GitLab 專案設定 → CI/CD → Variables 需新增 protected+masked 變數 SOPS_AGE_KEY，" >&2
  echo "內容為本機 ~/.config/sops/age/chepb-secrets.txt 的 age 私鑰全文。" >&2
  exit 1
fi
echo "$SOPS_AGE_KEY" > /tmp/age-key.txt
export SOPS_AGE_KEY_FILE=/tmp/age-key.txt

# 這個 job 的 rules.changes 只在 .env.prod.enc / .env.staging.enc 其中之一變更時
# 觸發，但兩個 env 彼此的可達性完全獨立（見 reseal-secrets.sh 檔頭）——只窄化到
# 這次真的變更的 env，未變更那邊若當下剛好不可達（例如暫時性網路問題）不該
# 連帶讓沒變更的部分也判定失敗。CI_COMMIT_BEFORE_SHA 抓不到或
# diff 不出東西（罕見邊界情況）一律回退成 prod+staging 都跑，不縮小範圍。
ENC_PROD="infra/k8s/apps/overlays/prod/sealed-secrets/.env.prod.enc"
ENC_STAGING="infra/k8s/apps/overlays/staging/sealed-secrets/.env.staging.enc"
ENVS_TO_RESEAL=(prod staging)
if [[ -n "${CI_COMMIT_BEFORE_SHA:-}" && "$CI_COMMIT_BEFORE_SHA" != "0000000000000000000000000000000000000000" ]]; then
  if git cat-file -e "${CI_COMMIT_BEFORE_SHA}^{commit}" 2>/dev/null || git fetch --depth=1 origin "$CI_COMMIT_BEFORE_SHA" 2>/dev/null; then
    CHANGED="$(git diff --name-only "$CI_COMMIT_BEFORE_SHA" HEAD -- "$ENC_PROD" "$ENC_STAGING" 2>/dev/null || true)"
    if [[ -n "$CHANGED" ]]; then
      ENVS_TO_RESEAL=()
      grep -qF "$ENC_PROD" <<<"$CHANGED" && ENVS_TO_RESEAL+=(prod)
      grep -qF "$ENC_STAGING" <<<"$CHANGED" && ENVS_TO_RESEAL+=(staging)
    fi
  fi
fi

bash scripts/ops/reseal-secrets.sh "${ENVS_TO_RESEAL[@]}"
rm -f /tmp/age-key.txt

GENERATED=(
  infra/k8s/apps/overlays/prod/sealed-secrets/chepb-app-secret.yaml
  infra/k8s/apps/overlays/staging/sealed-secrets/chepb-app-secret.yaml
  infra/k8s/apps/overlays/prod/sealed-secrets/litellm-api-key-secret.yaml
  infra/k8s/apps/overlays/staging/sealed-secrets/litellm-api-key-secret.yaml
)
if git diff --exit-code -- "${GENERATED[@]}"; then
  echo "chepb-app-secret 已是最新，無需 commit。"
else
  git add "${GENERATED[@]}"
  git commit -m "ci: reseal chepb-app-secret from SOPS source"
  git push origin "HEAD:${CI_COMMIT_REF_NAME}"
fi
