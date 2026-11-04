#!/usr/bin/env bash
set -euo pipefail

# promote-prod 第 3 步：把這次要發的內容合併進 main，在合併 commit 建 prod/vX.Y.Z（docs/promote-prod.md 的版號
# 規則）。Argo CD 追最高版本的 prod/v* tag（docs/decisions.md D5），建 tag 即上線，不需要再改任何清單。
# 有新映像時先合併映像 MR、tag 建在它的合併 commit；只發清單變更時 tag 建在本 pipeline 的 commit（已過 validate）。
#
# 映像 MR 這樣合併：
# - push option 開 MR 並設 squash auto-merge：CI_JOB_TOKEN 能 push（專案設定 Allow Git push requests to the
#   repository），不能呼叫 MR API。
# - 專案要求 pipeline 成功才能合併。push option 開 MR 時 GitLab 會建 MR pipeline（merge_request_event），它就是
#   MR 的 head pipeline（2026-11-04 dry-run 實測）。
# - 專案是 fast-forward 合併，Image Updater 常推 main：main 前進而 MR 還沒合併時，在新 main 上重做、force push。
#   job token 的 push 不觸發 pipeline，所以重做的輪次以 CI_JOB_TOKEN 呼叫 trigger API 觸發分支 pipeline
#   （.gitlab-ci.yml 的 workflow 放行 promote-prod/* 的 trigger pipeline）；MR 的 head pipeline 是該 SHA 最新的 pipeline。
#   合併的判準是 main 上的 prod overlay 與本分支相同（squash 會產生新 commit，不能比 SHA）。
# CI_JOB_TOKEN 的身分是按下 promote-prod 的人：建 protected tag prod/* 需要 Maintainer。
#
# dry-run（PROMOTE_DRY_RUN=true）：開 MR 之前先試推一個 dry-run/<iid> tag 再刪掉（確認能建 tag；放在 MR pipeline
# 取原始碼之前，避免它撞上 tag 正在刪除）；映像 MR 加 draft，auto-merge 照設、pipeline 照跑，不會合併；不建 prod tag。
# 收尾見 docs/promote-prod.md。

OUT=promote
# shellcheck disable=SC1091
. "$OUT/promote.env"
if [ "$PROMOTE_CHANGED" != "true" ]; then
  echo "沒有要發的內容。"
  exit 0
fi

PROD=apps/overlays/prod/kustomization.yaml
IID="${CI_PIPELINE_IID:?}"
BRANCH="promote-prod/${IID}"
WAIT_SECONDS="${PROMOTE_WAIT_SECONDS:-2400}"
POLL_SECONDS="${PROMOTE_POLL_SECONDS:-30}"
API="${CI_API_V4_URL:?}/projects/${CI_PROJECT_ID:?}"
DRY_RUN="${PROMOTE_DRY_RUN:-false}"
TOOL="$(mktemp -d)"
# 每輪都 checkout 新 main，工作樹裡的腳本會跟著換；先複製出來。
cp "$(dirname "${BASH_SOURCE[0]}")"/{promote-images.py,prod_tags.py,gitlab-release.sh} ci/scripts/_registry.py "$TOOL/"
cp "$OUT/images.yaml" "$TOOL/images.yaml"
TAGS="$(awk '/newTag:/{t=$2; sub(/@.*/, "", t); printf "%s%s", sep, t; sep=" / "}' "$TOOL/images.yaml")"
release_commit="$PROMOTE_SOURCE_SHA"

if [ "$DRY_RUN" = true ]; then
  git tag -f "dry-run/${IID}" "$release_commit"
  git push -q origin "refs/tags/dry-run/${IID}"
  git push -q origin --delete "refs/tags/dry-run/${IID}"
  echo "dry-run：job token 可推 tag（dry-run/${IID} 已推並刪除）。"
fi

if [ "$PROMOTE_IMAGES_CHANGED" = "true" ]; then
  draft=""
  [ "$DRY_RUN" = true ] && draft="-o merge_request.draft"
  title="ci: promote to prod (${TAGS})"
  deadline=$((SECONDS + WAIT_SECONDS))
  attempt=0
  merged=""
  while [ -z "$merged" ]; do
    attempt=$((attempt + 1))
    git fetch -q origin main
    base="$(git rev-parse origin/main)"
    git checkout -q -f -B "$BRANCH" origin/main
    rc=0
    PYTHONPATH="$TOOL" python3 "$TOOL/promote-images.py" "$TOOL/images.yaml" "$PROD" || rc=$?
    case "$rc" in
      0) ;;
      3) if [ "$attempt" -eq 1 ]; then echo "main 的 prod overlay 已是這組映像，以本 pipeline 的 commit 晉升。"; break; fi
         merged="$(git rev-parse origin/main)"; break ;;
      *) exit "$rc" ;;
    esac
    git add "$PROD"
    git commit -q -F - <<MSG
${title}

來源：${PROMOTE_SOURCE_SHA}（pipeline ${CI_PIPELINE_URL:?}）。digest 解析、契約實檢、container scan 已通過。
Scan-Exemptions-Commit: ${PROMOTE_EXEMPTIONS_SHA:?}
MSG
    # $draft 不加引號：空字串時不帶參數，有值時是 `-o merge_request.draft` 兩個字。
    # shellcheck disable=SC2086
    git push -q --force origin "HEAD:refs/heads/${BRANCH}" \
      -o merge_request.create -o merge_request.target=main \
      -o merge_request.auto_merge -o merge_request.squash -o merge_request.remove_source_branch \
      -o merge_request.title="${title}" \
      -o merge_request.description="由 promote-prod 自動開立並合併（pipeline ${CI_PIPELINE_URL}）。CI 守門全綠即 squash auto-merge，合併後建 prod tag。" \
      $draft
    echo "${BRANCH} 第 ${attempt} 輪：$(git rev-parse --short HEAD)（base $(git rev-parse --short "$base")）"
    pipeline_id=""
    if [ "$attempt" -gt 1 ]; then
      pipeline="$(curl -fsS -X POST --form "token=${CI_JOB_TOKEN:?}" --form "ref=${BRANCH}" "${API}/trigger/pipeline")"
      pipeline_id="$(printf '%s' "$pipeline" | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')"
      echo "重做的輪次觸發 pipeline：$(printf '%s' "$pipeline" | python3 -c 'import json,sys;print(json.load(sys.stdin)["web_url"])')"
    else
      echo "MR pipeline 由開 MR 自動建立：${CI_PROJECT_URL:?}/-/merge_requests?source_branch=${BRANCH}"
    fi
    if [ -n "$draft" ]; then
      echo "dry-run：映像 MR 是 draft，不會合併。"
      break
    fi
    while :; do
      [ "$SECONDS" -lt "$deadline" ] || { echo "ERROR: ${WAIT_SECONDS}s 內未合併；MR 與分支 ${BRANCH} 保留供查。" >&2; exit 1; }
      sleep "$POLL_SECONDS"
      # 讀不到 pipeline 狀態（job token 不一定能讀 pipelines API）就只等合併或逾時。
      status=""
      [ -n "$pipeline_id" ] && status="$(curl -fsS -H "JOB-TOKEN: ${CI_JOB_TOKEN}" "${API}/pipelines/${pipeline_id}" 2>/dev/null \
        | python3 -c 'import json,sys;print(json.load(sys.stdin)["status"])' 2>/dev/null || true)"
      case "$status" in
        failed|canceled) echo "ERROR: pipeline ${pipeline_id} ${status}，不合併。" >&2; exit 1 ;;
      esac
      [ "$(git ls-remote origin refs/heads/main | cut -f1)" = "$base" ] && continue
      git fetch -q origin main
      if git show "origin/main:${PROD}" | cmp -s - "$PROD"; then
        for c in $(git rev-list --reverse "${base}..origin/main"); do
          if git show "${c}:${PROD}" | cmp -s - "$PROD"; then merged="$c"; break; fi
        done
        echo "${BRANCH} 已合併：$(git rev-parse --short "$merged")"
        break
      fi
      echo "main 已前進（$(git rev-parse --short origin/main)），在新 main 上重做。"
      break
    done
  done
  [ -n "$merged" ] && release_commit="$merged"
fi

TAG="$(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$TOOL/prod_tags.py" next)"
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
