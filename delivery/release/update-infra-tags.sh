#!/usr/bin/env bash
set -euo pipefail

# 統一處理 update-infra-staging 與 update-infra-prod 的 GitOps 標籤更新與 Commit
ENV_NAME="${1:?Usage: $0 <staging|prod>}"

KUSTOMIZATION="infra/k8s/apps/overlays/${ENV_NAME}/kustomization.yaml"
FE_TAG="${FRONTEND_IMAGE_TAG:-}"
BK_TAG="${BACKEND_IMAGE_TAG:-}"
EMB_TAG="${EMBEDDING_IMAGE_TAG:-}"
BM_TAG="${BASEMAP_IMAGE_TAG:-}"
PW_TAG="${PARSE_WORKER_IMAGE_TAG:-}"

# Fail hard on missing tags — an empty newTag: breaks ArgoCD manifest parsing.
if [ -z "$FE_TAG" ] || [ -z "$BK_TAG" ] || [ -z "$EMB_TAG" ] || [ -z "$BM_TAG" ] || [ -z "$PW_TAG" ]; then
  echo "ERROR: image tag dotenv 缺失（build artifact 可能已過期）。" >&2
  echo "請重跑本 commit 的 pipeline 後再部署。" >&2
  exit 1
fi

# 之後的步驟會 checkout 別的 commit（promote 的重試與收尾、publish 的基底），工作樹裡的
# infra/delivery/release 隨時會換成別的版本甚至消失：2026-09-15 首次 promote 就是 promote-prod-via-mr.sh
# 收尾切回 runner 殘留的舊本機 main，接著 publish-env-tag.sh 找不到（exit 127）。
# 先把要用的工具複製出來，一律從這份副本呼叫。
TOOLS="$(mktemp -d)"
cp "$CI_PROJECT_DIR"/infra/delivery/release/{set-image-tag,set-app-image-tags,promote-prod-via-mr,publish-env-tag}.sh "$TOOLS"/

bash "$TOOLS/set-app-image-tags.sh" "$KUSTOMIZATION" "$FE_TAG" "$BK_TAG" "$EMB_TAG" "$BM_TAG" "$PW_TAG"

# main 上的 overlay newTag 是紀錄；ArgoCD 實際部署的是
# 下面 publish-env-tag.sh 發布的 deploy/<env> tag。映像 tag 沒變不代表不用發布：manifest-only
# 的 MR 也要靠這一步才會上線。
if git diff --exit-code; then
  echo "${ENV_NAME} tags already up to date on main, skipping record commit."
else
  git add "$KUSTOMIZATION"

  if [ "$ENV_NAME" = "staging" ]; then
    git commit -m "ci: deploy to staging (fe $FE_TAG / bk $BK_TAG / emb $EMB_TAG / bm $BM_TAG / pw $PW_TAG)"
    git push origin "HEAD:${CI_COMMIT_REF_NAME}"
  else
    # prod 不直接 push main：改走側分支 + 開 MR + 立即合併，讓每次 promote 留下可審查的
    # diff／稽核紀錄，tag 本身仍是這次 pipeline 算出、通過 container-scan 的確定值
    # （評估過 Argo CD Image Updater 的 registry 輪詢模式取代——它看不到 container-scan
    # 這個 CI 閘門，會繞過 CVE 掃描，故不採用）。
    bash "$TOOLS/promote-prod-via-mr.sh" "$FE_TAG" "$BK_TAG" "$EMB_TAG" "$BM_TAG" "$PW_TAG"
  fi
fi

bash "$TOOLS/publish-env-tag.sh" "$ENV_NAME" "$FE_TAG" "$BK_TAG" "$EMB_TAG" "$BM_TAG" "$PW_TAG"
