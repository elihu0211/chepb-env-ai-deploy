#!/usr/bin/env bash
# Reseal chepb-app-secret + litellm-api-key-secret for both namespaces from
# SOPS-encrypted source-of-truth. LLM_API_KEY is split into its own Secret so
# LLM provider churn (this repo's highest-frequency edit, see git log on
# chepb-app-secret.yaml) can't accidentally clobber unrelated keys when
# resealing — same isolation already used by litellm-master-key-secret /
# litellm-salt-key-secret. .env.*.enc stays the single edit point for humans;
# the split only happens at this reseal/output stage.
# Usage: bash scripts/ops/reseal-secrets.sh [env ...]
#   無參數 = prod + staging 都跑（本機手動 rotate 慣用）；CI 呼叫時會帶只有
#   .env.<env>.enc 真的變更的那幾個 env，見 ci/release/reseal-app-secret-commit.sh。
# Prerequisites: sops, age, kubeseal, kubectl（prod 才需要 kubectl context；
# staging 走公開憑證 URL，不需要）, curl（僅 staging 需要）
#
# prod（TWCC）與 staging（staging-server）自 TWCC 遷移後是兩台完全獨立的實體叢集，
# 各自有自己的 sealed-secrets controller/cert——不能只 fetch 一次 cert 套用兩邊
# （TWCC bootstrap 期間才第一次真正撞見：對兩邊套用同一顆 cert，其中一邊必定
# 解密失敗，且是靜默失敗，直到對應 workload 因缺 env var 開始 crash 才會被發現）。
# 逐一為每個環境各自取得 cert；某一邊取不到就讓那個環境明確失敗、跳過，不拿
# 別的環境的 cert 頂替（那只會製造出解不開的密文，比完全不產出更糟）。兩邊
# 各自獨立失敗不互相阻擋。
#
# prod 對 CI 物理隔離（管理連線僅走內部管理網路，見 AGENTS.md），`--context
# twcc-prod` 在 CI pod 裡永遠不存在，這是預期中的正常跳過。
#
# staging 走公鑰憑證的公開 URL（`kubeseal --cert <URL>`，sealed-secrets 官方
# README「Use Certificate from URL」記載的離線用法），不再嘗試 kubectl context
# 或 in-cluster service account——2026-08-06 CI runner 遷移到自架 GitLab 自己的
# gitlab-server 叢集後，CI job pod 跟 chepb-staging 不是同一個叢集，「in-cluster
# 免 --context」這條路徑打的其實是 gitlab-server 自己另一套不相干的
# sealed-secrets（長得像 RBAC 403，實際是打錯叢集）。公鑰憑證本身不是機密
# （只用來加密，私鑰仍只在 controller 內），公開曝露這份憑證是官方預期用法，
# 見 infrastructure/overlays/staging/cluster-network/
# sealed-secrets-cert-expose.yaml。此舉同時讓本機手動重簽 staging 也不再需要
# `default` kubectl context。
set -uo pipefail

REPO="$(git rev-parse --show-toplevel)"
export SOPS_AGE_KEY_FILE="${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/chepb-secrets.txt}"
STAGING_CERT_URL="https://chepb-sealed-secrets-staging.envkm.thu.edu.tw/v1/cert.pem"

if [[ ! -f "$SOPS_AGE_KEY_FILE" ]]; then
  echo "ERROR: age key not found at $SOPS_AGE_KEY_FILE" >&2
  exit 1
fi

if [[ $# -gt 0 ]]; then
  ENVS=("$@")
else
  ENVS=(prod staging)
fi

FAILED_ENVS=()

for ENV in "${ENVS[@]}"; do
  (
    set -euo pipefail
    NS=$([ "$ENV" = "staging" ] && echo chepb-staging || echo chepb)
    ENC="$REPO/apps/overlays/${ENV}/sealed-secrets/.env.${ENV}.enc"
    CERT="/tmp/sealed-secrets-pub-${ENV}.pem"

    if [[ ! -f "$ENC" ]]; then
      echo "ERROR: $ENC not found" >&2
      exit 1
    fi

    FETCH_ERR="/tmp/fetch-cert-err-${ENV}.log"
    FETCH_OK=1
    if [[ "$ENV" == "staging" ]]; then
      curl -fsS "$STAGING_CERT_URL" -o "$CERT" 2>"$FETCH_ERR" || FETCH_OK=0
    else
      kubeseal --fetch-cert --context twcc-prod --controller-namespace sealed-secrets \
        > "$CERT" 2>"$FETCH_ERR" || FETCH_OK=0
    fi
    if [[ "$FETCH_OK" -eq 0 ]]; then
      echo "ERROR: 取得 sealed-secrets 公鑰憑證失敗，env '$ENV' — skipping $ENV（不拿不匹配的 cert 頂替重簽）：" >&2
      cat "$FETCH_ERR" >&2
      rm -f "$FETCH_ERR"
      exit 1
    fi
    rm -f "$FETCH_ERR"

    sops --decrypt --input-type dotenv --output-type dotenv "$ENC" > "/tmp/keys-${ENV}.env"

    COUNT=$(wc -l < "/tmp/keys-${ENV}.env")
    if [[ "$COUNT" -lt 10 ]]; then
      echo "ERROR: $ENV only has $COUNT keys after decrypt, aborting" >&2
      exit 1
    fi

    if ! grep -q '^LLM_API_KEY=' "/tmp/keys-${ENV}.env"; then
      echo "ERROR: $ENV .env missing LLM_API_KEY, aborting" >&2
      exit 1
    fi
    grep '^LLM_API_KEY=' "/tmp/keys-${ENV}.env" > "/tmp/keys-${ENV}-llm.env"
    grep -v '^LLM_API_KEY=' "/tmp/keys-${ENV}.env" > "/tmp/keys-${ENV}-app.env"

    kubectl create secret generic chepb-app-secret \
      --from-env-file="/tmp/keys-${ENV}-app.env" \
      --namespace "$NS" --dry-run=client -o yaml | \
    kubeseal --format yaml \
      --cert "$CERT" \
      --namespace "$NS" \
      > "$REPO/apps/overlays/${ENV}/sealed-secrets/chepb-app-secret.yaml"

    kubectl create secret generic litellm-api-key-secret \
      --from-env-file="/tmp/keys-${ENV}-llm.env" \
      --namespace "$NS" --dry-run=client -o yaml | \
    kubeseal --format yaml \
      --cert "$CERT" \
      --namespace "$NS" \
      > "$REPO/apps/overlays/${ENV}/sealed-secrets/litellm-api-key-secret.yaml"

    echo "✓ $ENV resealed (chepb-app-secret: $((COUNT - 1)) keys, litellm-api-key-secret: 1 key)"
  )
  if [[ $? -ne 0 ]]; then
    FAILED_ENVS+=("$ENV")
  fi
  rm -f "/tmp/sealed-secrets-pub-${ENV}.pem" "/tmp/keys-${ENV}.env" "/tmp/keys-${ENV}-llm.env" "/tmp/keys-${ENV}-app.env"
done

if [[ ${#FAILED_ENVS[@]} -gt 0 ]]; then
  # prod 在 CI 一定連不到（見檔頭說明），這是設計上預期的跳過，不當作 job 失敗；
  # 若 staging 也在名單裡，代表出了非預期問題，仍要照舊硬失敗。
  if [[ "${CI:-}" == "true" && "${FAILED_ENVS[*]}" == "prod" ]]; then
    echo "prod skipped in CI (physically isolated cluster, unreachable by design) — reseal it manually from a machine with the twcc-prod kubectl context." >&2
  else
    echo "FAILED envs: ${FAILED_ENVS[*]} — their output files were NOT touched. Reseal those manually from a machine with the right kubectl context." >&2
    exit 1
  fi
fi

echo "Done. Review the diff and commit."
