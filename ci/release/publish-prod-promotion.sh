#!/usr/bin/env bash
set -euo pipefail

# promote-prod 第 3 步：把這次要發的內容合併進 main，在合併 commit 建 prod/vX.Y.Z（docs/promote-prod.md 的版號
# 規則）。Argo CD 追最高版本的 prod/v* tag（docs/decisions.md D5），建 tag 即上線。
# 版號只在這裡算一次（prod_tags.py next），同時寫進 prod overlay 的版本標籤 app.kubernetes.io/version
# （apps/overlays/prod/version，D9）與 tag 名，所以每次晉升都有一個 MR、tag 一律建在它的合併 commit。
#
# 晉升 MR 這樣合併（只用 GitLab Free 功能）：
# - push option 開 MR 並設 squash auto-merge：CI_JOB_TOKEN 能 push（專案設定 Allow Git push requests to the
#   repository），不能呼叫 MR API。
# - 開 MR 時 GitLab 會建 MR pipeline（merge_request_event），它就是 MR 的 head pipeline，專案要求它成功才能合併
#   （2026-11-04 dry-run 實測）。
# - 專案的合併方式是 merge commit：Image Updater 推 main 讓目標分支前進時不需要 rebase，auto-merge 不會被中斷
#   （晉升只改 prod overlay，Image Updater 只改 staging overlay，不會衝突）。
# - 合併的判準是 main 的 first-parent 歷史上出現版本標籤檔與本分支相同的 commit（每次晉升的版本不同），那就是 merge commit；
#   squash 會產生新 commit，不能比 SHA。
# CI_JOB_TOKEN 的身分是按下 promote-prod 的人：建 protected tag prod/* 需要 Maintainer。
#
# smoke test：建 tag 之前先記下 prod 現況（baseline），建 tag 與 Release 之後等 Argo CD 同步再驗，晉升前通過、
# 晉升後失敗的項目觸發 rollback-prod.sh（verify-prod-promotion.sh、smoke_prod.py）。
#
# dry-run（PROMOTE_DRY_RUN=true）：開 MR 之前先試推一個 dry-run/<iid> tag 再刪掉（確認能建 tag；放在 MR pipeline
# 取原始碼之前，避免它撞上 tag 正在刪除）；MR 加 draft，auto-merge 照設、pipeline 照跑，不會合併；不建 prod tag。
# 收尾見 docs/promote-prod.md。

OUT=promote
# shellcheck disable=SC1091
. "$OUT/promote.env"
if [ "$PROMOTE_CHANGED" != "true" ]; then
  echo "沒有要發的內容。"
  exit 0
fi

PROD=apps/overlays/prod/kustomization.yaml
VERSION_FILE=apps/overlays/prod/version/kustomization.yaml
IID="${CI_PIPELINE_IID:?}"
BRANCH="promote-prod/${IID}"
WAIT_SECONDS="${PROMOTE_WAIT_SECONDS:-2400}"
POLL_SECONDS="${PROMOTE_POLL_SECONDS:-30}"
DRY_RUN="${PROMOTE_DRY_RUN:-false}"
TOOL="$(mktemp -d)"
# 之後會 checkout main，工作樹裡的腳本會跟著換；先複製出來。
cp "$(dirname "${BASH_SOURCE[0]}")"/{promote-images.py,prod_tags.py,gitlab-release.sh,field-type-changes.py,rollback-prod.sh,smoke_prod.py,verify-prod-promotion.sh} ci/scripts/_registry.py ci/scripts/_app_contract.py "$TOOL/"
cp "$OUT/images.yaml" "$TOOL/images.yaml"
TAGS="$(awk '/newTag:/{t=$2; sub(/@.*/, "", t); printf "%s%s", sep, t; sep=" / "}' "$TOOL/images.yaml")"
# 版號的唯一產生點：tag 名、MR 標題與 app.kubernetes.io/version 都由它而來。
TAG="$(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$TOOL/prod_tags.py" next)"
VERSION="${TAG#prod/}"
release_commit="$PROMOTE_SOURCE_SHA"

if [ "$DRY_RUN" = true ]; then
  git tag -f "dry-run/${IID}" "$release_commit"
  git push -q origin "refs/tags/dry-run/${IID}"
  git push -q origin --delete "refs/tags/dry-run/${IID}"
  echo "dry-run：job token 可推 tag（dry-run/${IID} 已推並刪除）。"
fi

# smoke test 的晉升前基準：prod 追 tag，到建 tag 之前都還是舊版。dry-run 也跑（唯讀），順便驗帳號與流程。
PROMOTE_LIVE="$PROMOTE_LIVE" bash "$TOOL/verify-prod-promotion.sh" baseline "$OUT"

draft=""
[ "$DRY_RUN" = true ] && draft="-o merge_request.draft"
title="ci: promote to prod ${VERSION} (${TAGS})"
git fetch -q origin main
base="$(git rev-parse origin/main)"
git checkout -q -f -B "$BRANCH" origin/main
rc=0
PYTHONPATH="$TOOL" python3 "$TOOL/promote-images.py" "$TOOL/images.yaml" "$PROD" || rc=$?
case "$rc" in
  0|3) ;;  # 3：main 的 prod overlay 已是這組映像（只發清單變更）
  *) exit "$rc" ;;
esac
(cd "$(dirname "$VERSION_FILE")" && kustomize edit add label --without-selector --force "app.kubernetes.io/version:${VERSION}")
git add "$PROD" "$VERSION_FILE"
git commit -q -F - <<MSG
${title}

來源：${PROMOTE_SOURCE_SHA}（pipeline ${CI_PIPELINE_URL:?}）。digest 解析、契約實檢、container scan 已通過。
Scan-Exemptions-Commit: ${PROMOTE_EXEMPTIONS_SHA:-（未掃描：映像與上一版相同）}
MSG
# 發版前提示（不阻擋）：上一版到這一版，容器 env 欄位 value／valueFrom 型態改變的項目（docs/promote-prod.md「欄位型態變更」）。
git worktree add -q --detach "$TOOL/live" "refs/tags/${PROMOTE_LIVE}"
kustomize build "$TOOL/live/apps/overlays/prod" > "$TOOL/live.yaml"
kustomize build apps/overlays/prod > "$TOOL/new.yaml"
git worktree remove --force "$TOOL/live"
TYPE_CHANGES="$(python3 "$TOOL/field-type-changes.py" "$TOOL/live.yaml" "$TOOL/new.yaml")"
if [ -n "$TYPE_CHANGES" ]; then
  echo "提醒：本次發版有欄位改了型態；若該欄位曾被 Argo CD 以外的控制器寫過，同步會失敗，需要在這次發版加 Replace=true："
  echo "$TYPE_CHANGES"
fi
# $draft 不加引號：空字串時不帶參數，有值時是 `-o merge_request.draft` 兩個字。
# shellcheck disable=SC2086
git push -q origin "HEAD:refs/heads/${BRANCH}" \
  -o merge_request.create -o merge_request.target=main \
  -o merge_request.auto_merge -o merge_request.squash -o merge_request.remove_source_branch \
  -o merge_request.title="${title}" \
  -o merge_request.description="由 promote-prod 自動開立並合併（pipeline ${CI_PIPELINE_URL}）。CI 守門全綠即 squash auto-merge，合併後在 merge commit 建 prod tag。" \
  $draft
echo "${BRANCH}：$(git rev-parse --short HEAD)（base $(git rev-parse --short "$base")）；MR pipeline 由開 MR 自動建立：${CI_PROJECT_URL:?}/-/merge_requests?source_branch=${BRANCH}"
if [ -n "$draft" ]; then
  echo "dry-run：晉升 MR 是 draft，不會合併。"
else
  deadline=$((SECONDS + WAIT_SECONDS))
  merged=""
  while [ -z "$merged" ]; do
    [ "$SECONDS" -lt "$deadline" ] || { echo "ERROR: ${WAIT_SECONDS}s 內未合併；MR 與分支 ${BRANCH} 保留供查。" >&2; exit 1; }
    sleep "$POLL_SECONDS"
    git fetch -q origin main
    for c in $(git rev-list --first-parent --reverse "${base}..origin/main"); do
      if git show "${c}:${VERSION_FILE}" | cmp -s - "$VERSION_FILE"; then merged="$c"; break; fi
    done
  done
  echo "${BRANCH} 已合併：merge commit $(git rev-parse --short "$merged")"
  release_commit="$merged"
fi

# GitLab Release 的 description：原生的晉升紀錄與 changelog。
NOTES="$OUT/release-notes.md"
{
  echo "## 晉升 ${TAG}"
  echo
  echo "- 上一版：${PROMOTE_LIVE}"
  echo "- 來源 staging commit：${PROMOTE_SOURCE_SHA}（\`apps/overlays/staging\` 的 \`images:\`）"
  echo "- tag 所在 commit：${release_commit}"
  echo "- 掃描豁免（程式碼庫）：${PROMOTE_EXEMPTIONS_SHA:-（未掃描：映像與上一版相同）}"
  echo "- Pipeline：${CI_PIPELINE_URL}"
  echo
  if [ -n "$TYPE_CHANGES" ]; then
    echo "### 欄位型態變更（提醒）"
    echo
    echo "$TYPE_CHANGES"
    echo
  fi
  echo "### 映像"
  echo
  PYTHONPATH="$TOOL" python3 "$TOOL/promote-images.py" --table "$TOOL/images.yaml"
} > "$NOTES"
if [ "$DRY_RUN" = true ]; then
  echo "dry-run：正式會建 ${TAG} @ $(git rev-parse --short "$release_commit")。"
  PROMOTE_DRY_RUN=true bash "$TOOL/gitlab-release.sh" "$TAG" "$NOTES"
  exit 0
fi
git tag -a "$TAG" "$release_commit" -F - <<MSG
prod ${TAG#prod/}

上一版：${PROMOTE_LIVE}
映像：${TAGS}
來源：${PROMOTE_SOURCE_SHA}
Pipeline: ${CI_PIPELINE_URL}
Scan-Exemptions-Commit: ${PROMOTE_EXEMPTIONS_SHA:-（未掃描：映像與上一版相同）}
MSG
git push -q origin "refs/tags/${TAG}"
PROMOTE_DRY_RUN=false bash "$TOOL/gitlab-release.sh" "$TAG" "$NOTES"
echo "已晉升 ${TAG} @ $(git rev-parse --short "$release_commit")（上一版 ${PROMOTE_LIVE}）；Argo CD 會改追這個 tag。"
# 晉升後 smoke test；有退步就自動回退，job 的 exit code 取自它（docs/promote-prod.md）。
PROMOTE_LIVE="$PROMOTE_LIVE" PROMOTE_TAG="$TAG" bash "$TOOL/verify-prod-promotion.sh" verify "$OUT"
