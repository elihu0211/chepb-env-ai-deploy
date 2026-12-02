#!/usr/bin/env bash
set -euo pipefail

# promote-prod 第 3 步：把這次要發的內容合併進 main，在合併 commit 建 prod/vX.Y.Z（docs/promote-prod.md 的版號
# 規則）。Argo CD 追最高版本的 prod/v* tag（docs/decisions.md D5），建 tag 即上線。
# 版號只在這裡算一次（prod_tags.py next），同時寫進 prod overlay 的版本標籤 app.kubernetes.io/version
# （apps/overlays/prod/version，D9）與 tag 名，所以每次晉升都有一個 PR、tag 一律建在它的合併 commit。
#
# 晉升 PR 這樣合併：
# - 用 CI App 的權杖（GH_TOKEN）推分支、開 PR 並設 squash auto-merge（gh pr merge --auto）：權杖不是 GITHUB_TOKEN，
#   PR 才會觸發 ci.yml。auto-merge 需要倉庫開 Allow auto-merge，且 main 的 ruleset 以 ci-ok 為必要檢查；
#   ruleset 不勾「分支需為最新」，Image Updater 推 main 讓目標分支前進時，auto-merge 不會被打斷
#   （晉升只改 prod overlay，Image Updater 只改 staging overlay，不會衝突）。
# - 合併的判準是 PR 狀態變成 MERGED，tag 建在 GitHub 回報的合併 commit（squash 會產生新 commit，不能比 SHA）。
# 建 prod/* tag 只有 CI App 能做（tag ruleset）；誰能觸發本流程由 promote-prod.yml 的 environment 與 if 決定。
#
# smoke test：建 tag 之前先記下 prod 現況（baseline），建 tag 與 Release 之後由 workflow 的下一個 step
# 呼叫 verify-prod-promotion.sh 等 Argo CD 同步再驗；晉升前通過、晉升後失敗的項目觸發 rollback-prod.sh。
#
# dry-run（PROMOTE_DRY_RUN=true）：開 PR 之前先試推一個 dry-run/<run> tag 再刪掉（確認權杖能建 tag）；PR 是 draft、
# 不設 auto-merge，等它的 ci 跑完回報結果後關閉 PR、刪分支；不建 prod tag。收尾見 docs/promote-prod.md。

OUT=promote
# shellcheck disable=SC1091
. "$OUT/promote.env"
if [ "$PROMOTE_CHANGED" != "true" ]; then
  echo "沒有要發的內容。"
  exit 0
fi

PROD=apps/overlays/prod/kustomization.yaml
VERSION_FILE=apps/overlays/prod/version/kustomization.yaml
RUN="${GITHUB_RUN_NUMBER:?}-${GITHUB_RUN_ATTEMPT:?}"
RUN_URL="${RUN_URL:?}"
BRANCH="promote-prod/${RUN}"
WAIT_SECONDS="${PROMOTE_WAIT_SECONDS:-2400}"
POLL_SECONDS="${PROMOTE_POLL_SECONDS:-30}"
DRY_RUN="${PROMOTE_DRY_RUN:-false}"
TOOL="$(mktemp -d)"
# 之後會 checkout main，工作樹裡的腳本會跟著換；先複製出來。
cp "$(dirname "${BASH_SOURCE[0]}")"/{promote-images.py,prod_tags.py,field-type-changes.py,rollback-prod.sh,smoke_prod.py,verify-prod-promotion.sh} ci/scripts/_registry.py ci/scripts/_app_contract.py "$TOOL/"
cp "$OUT/images.yaml" "$TOOL/images.yaml"
TAGS="$(awk '/newTag:/{t=$2; sub(/@.*/, "", t); printf "%s%s", sep, t; sep=" / "}' "$TOOL/images.yaml")"
# 版號的唯一產生點：tag 名、PR 標題與 app.kubernetes.io/version 都由它而來。
TAG="$(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$TOOL/prod_tags.py" next)"
VERSION="${TAG#prod/}"
release_commit="$PROMOTE_SOURCE_SHA"

# 看某個 PR 的檢查：pass／fail／pending（還沒有任何檢查也算 pending）。
pr_checks() {
  local buckets
  buckets="$(gh pr checks "$1" --json bucket --jq '[.[].bucket] | unique | join(" ")' 2> /dev/null || true)"
  case " ${buckets} " in
    *" fail "* | *" cancel "*) echo fail ;;
    "  " | *" pending "*) echo pending ;;
    *) echo pass ;;
  esac
}

if [ "$DRY_RUN" = true ]; then
  git tag -f "dry-run/${RUN}" "$release_commit"
  git push -q origin "refs/tags/dry-run/${RUN}"
  git push -q origin --delete "refs/tags/dry-run/${RUN}"
  echo "dry-run：權杖可推 tag（dry-run/${RUN} 已推並刪除）。"
fi

# smoke test 的晉升前基準：prod 追 tag，到建 tag 之前都還是舊版。dry-run 也跑（唯讀），順便驗流程。
PROMOTE_LIVE="$PROMOTE_LIVE" bash "$TOOL/verify-prod-promotion.sh" baseline "$OUT"

draft=()
[ "$DRY_RUN" = true ] && draft=(--draft)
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

來源：${PROMOTE_SOURCE_SHA}（${RUN_URL}）。digest 解析、契約實檢、container scan 已通過。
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
git push -q origin "HEAD:refs/heads/${BRANCH}"
pr_url="$(gh pr create --base main --head "$BRANCH" --title "$title" ${draft[@]+"${draft[@]}"} --body "由 promote-prod 自動開立並合併（${RUN_URL}）。ci 全綠即 squash auto-merge，合併後在 merge commit 建 prod tag。")"
pr="${pr_url##*/}"
echo "${BRANCH}：$(git rev-parse --short HEAD)（base $(git rev-parse --short "$base")）；PR：${pr_url}"

if [ "$DRY_RUN" = true ]; then
  # draft 不能設 auto-merge，也不會合併：等它的 ci 跑完回報結果，再關掉 PR、刪分支。
  result=pending
  deadline=$((SECONDS + WAIT_SECONDS))
  while [ "$result" = pending ] && [ "$SECONDS" -lt "$deadline" ]; do
    sleep "$POLL_SECONDS"
    result="$(pr_checks "$pr")"
  done
  git checkout -q -f "$PROMOTE_SOURCE_SHA"  # 目前在要刪的分支上
  gh pr close "$pr" --delete-branch --comment "dry-run 結束（${RUN_URL}）：ci ${result}，PR 不合併。" > /dev/null
  echo "dry-run：晉升 PR #${pr} 的 ci 結果是 ${result}，PR 已關閉、分支已刪除。"
  [ "$result" = pass ] || exit 1
else
  gh pr merge "$pr" --auto --squash || {
    echo "ERROR: 設不了 auto-merge：倉庫要開 Allow auto-merge，且 main 的 ruleset 要以 ci-ok 為必要檢查（docs/promote-prod.md）。PR #${pr} 與分支 ${BRANCH} 保留供查。" >&2
    exit 1
  }
  deadline=$((SECONDS + WAIT_SECONDS))
  merged=""
  while [ -z "$merged" ]; do
    [ "$SECONDS" -lt "$deadline" ] || { echo "ERROR: ${WAIT_SECONDS}s 內未合併；PR #${pr} 與分支 ${BRANCH} 保留供查。" >&2; exit 1; }
    sleep "$POLL_SECONDS"
    # 暫時性的 API 失敗不中斷等待，下一輪再問。
    read -r state commit <<< "$(gh pr view "$pr" --json state,mergeCommit --jq '[.state, (.mergeCommit.oid // "-")] | @tsv' 2> /dev/null || echo "UNKNOWN -")"
    case "$state" in
      MERGED) merged="$commit" ;;
      CLOSED) echo "ERROR: PR #${pr} 被關閉而沒有合併。" >&2; exit 1 ;;
    esac
    # 檢查紅燈就不會合併，不必等到逾時。
    if [ -z "$merged" ] && [ "$(pr_checks "$pr")" = fail ]; then
      echo "ERROR: PR #${pr} 的檢查失敗，不會合併；PR 與分支 ${BRANCH} 保留供查。" >&2
      exit 1
    fi
  done
  git fetch -q origin main
  git cat-file -e "${merged}^{commit}" 2> /dev/null || git fetch -q origin "$merged"
  echo "${BRANCH} 已合併：merge commit $(git rev-parse --short "$merged")"
  release_commit="$merged"
  git push -q origin --delete "$BRANCH" 2> /dev/null || true
fi

# GitHub Release 的 description：原生的晉升紀錄與 changelog。
NOTES="$OUT/release-notes.md"
{
  echo "## 晉升 ${TAG}"
  echo
  echo "- 上一版：${PROMOTE_LIVE}"
  echo "- 來源 staging commit：${PROMOTE_SOURCE_SHA}（\`apps/overlays/staging\` 的 \`images:\`）"
  echo "- tag 所在 commit：${release_commit}"
  echo "- 掃描豁免（程式碼庫）：${PROMOTE_EXEMPTIONS_SHA:-（未掃描：映像與上一版相同）}"
  echo "- Run：${RUN_URL}"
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
  echo "dry-run：正式會建 ${TAG} @ $(git rev-parse --short "$release_commit")，Release 內容如下："
  cat "$NOTES"
  exit 0
fi
git tag -a "$TAG" "$release_commit" -F - <<MSG
prod ${TAG#prod/}

上一版：${PROMOTE_LIVE}
映像：${TAGS}
來源：${PROMOTE_SOURCE_SHA}
Run: ${RUN_URL}
Scan-Exemptions-Commit: ${PROMOTE_EXEMPTIONS_SHA:-（未掃描：映像與上一版相同）}
MSG
git push -q origin "refs/tags/${TAG}"
gh release create "$TAG" --verify-tag --title "$TAG" --notes-file "$NOTES" > /dev/null
echo "已晉升 ${TAG} @ $(git rev-parse --short "$release_commit")（上一版 ${PROMOTE_LIVE}）；Argo CD 會改追這個 tag。"
# 交給下一個 step 做晉升後 smoke test；工作樹回到本次 run 的 commit，用它驗證過的腳本。
printf '%s=%s\n' PROMOTE_TAG "$TAG" >> "$OUT/promote.env"
git checkout -q -f "$PROMOTE_SOURCE_SHA"
