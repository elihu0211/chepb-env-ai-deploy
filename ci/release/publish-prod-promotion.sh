#!/usr/bin/env bash
set -euo pipefail

# promote-prod 第 2 步：驗證過的晉升 commit 直接推到 main，同一次推送建 prod/vX.Y.Z（docs/promote-prod.md 的版號
# 規則）。Argo CD 追最高版本的 prod/v* tag（docs/decisions.md D5），建 tag 即上線。
#
# 為什麼直接推、不開 PR（D22）：只用內建 GITHUB_TOKEN，不依賴 GitHub App。GITHUB_TOKEN 推的 commit 不會觸發其他
# workflow，晉升 commit 不會跑 ci，所以驗證在這裡自己做，通過才推：
#   以最新的 main 為底，寫入 prod 的 images:（promote/images.yaml 的同一組 digest）與版本標籤 → commit
#   → 在這個 commit 上跑 validate-kustomize.sh 與 run-deploy-gates.sh（與 ci 的 validate 同一組映像與腳本）。
#   kubeconform、kube-linter、trivy config、promtool 已在 workflow 前一個 job 的 ci 對同一個 base 跑過：晉升 commit
#   與它只差 prod overlay 的 images: 與版本標籤。
# 版號只在這裡算一次（prod_tags.py next），同時寫進 prod overlay 的版本標籤 app.kubernetes.io/version
# （apps/overlays/prod/version，D9）與 tag 名。
#
# main 與 tag 用一次 atomic push：要嘛兩個都成功，要嘛都沒變，不會出現「main 變了、tag 沒建」。
# main 在驗證期間前進（Image Updater 隨時推 staging overlay）時推送會被拒：從新的 main 重做並重新驗證，
# 最多 PROMOTE_PUSH_ATTEMPTS 次（預設 3）；被拒但 main 沒動，代表是權限或 ruleset 的問題，直接失敗。
#
# smoke test：先記下 prod 現況（baseline），推送後由 workflow 的下一個 step 呼叫 verify-prod-promotion.sh 等
# Argo CD 同步再驗；晉升前通過、晉升後失敗的項目觸發 rollback-prod.sh。
#
# dry-run（PROMOTE_DRY_RUN=true）：做完同樣的驗證，印出將推送的 diff 與將建的 tag，用 git push --dry-run 確認
# 權杖能推（不推送、不建 tag、不建 Release）。

OUT=promote
# shellcheck disable=SC1091
. "$OUT/promote.env"
if [ "$PROMOTE_CHANGED" != "true" ]; then
  echo "沒有要發的內容。"
  exit 0
fi

PROD=apps/overlays/prod/kustomization.yaml
VERSION_FILE=apps/overlays/prod/version/kustomization.yaml
RUN_URL="${RUN_URL:?}"
ATTEMPTS="${PROMOTE_PUSH_ATTEMPTS:-3}"
DRY_RUN="${PROMOTE_DRY_RUN:-false}"
TOOL="$(mktemp -d)"
# 之後會 checkout 最新的 main，工作樹裡的腳本會跟著換；先複製出來。
cp "$(dirname "${BASH_SOURCE[0]}")"/{promote-images.py,prod_tags.py,field-type-changes.py,rollback-prod.sh,smoke_prod.py,verify-prod-promotion.sh} ci/scripts/_registry.py ci/scripts/_app_contract.py "$TOOL/"
cp "$OUT/images.yaml" "$TOOL/images.yaml"
TAGS="$(awk '/newTag:/{t=$2; sub(/@.*/, "", t); printf "%s%s", sep, t; sep=" / "}' "$TOOL/images.yaml")"

# 部署門禁：與 ci.yml 的「建置每個 build root」「部署門禁」同一組映像與參數。容器掛載工作樹，只轉傳點名的變數
# （GH_TOKEN 與 git 憑證不在內）。基準 commit 讓 NetworkPolicy 轉換與 CNPG 儲存守門對 main 比對。
validate_tree() { # validate_tree <基準 commit>
  local run=(docker run --rm --user "$(id -u):$(id -g)" --env HOME=/tmp
    --env GIT_CONFIG_COUNT=1 --env GIT_CONFIG_KEY_0=safe.directory --env GIT_CONFIG_VALUE_0=/work
    --env RENDER_OUT=/work/rendered --volume "$PWD:/work" --workdir /work)
  "${run[@]}" "${IMG_ALPINE_K8S:?}" bash ci/scripts/validate-kustomize.sh
  "${run[@]}" --env CI=true --env GHCR_TOKEN --env "PR_BASE_SHA=$1" "$IMG_ALPINE_K8S" bash ci/scripts/run-deploy-gates.sh
}

# smoke test 的晉升前基準：prod 追 tag，到建 tag 之前都還是舊版。dry-run 也跑（唯讀），順便驗流程。
PROMOTE_LIVE="$PROMOTE_LIVE" bash "$TOOL/verify-prod-promotion.sh" baseline "$OUT"

attempt=1
while :; do
  git fetch -q origin main
  base="$(git rev-parse origin/main)"
  git checkout -q -f --detach "$base"
  # 版號的唯一產生點：tag 名、commit 標題與 app.kubernetes.io/version 都由它而來。
  TAG="$(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$TOOL/prod_tags.py" next)"
  VERSION="${TAG#prod/}"
  rc=0
  PYTHONPATH="$TOOL" python3 "$TOOL/promote-images.py" "$TOOL/images.yaml" "$PROD" || rc=$?
  case "$rc" in
    0|3) ;;  # 3：main 的 prod overlay 已是這組映像（只發清單變更）
    *) exit "$rc" ;;
  esac
  (cd "$(dirname "$VERSION_FILE")" && kustomize edit add label --without-selector --force "app.kubernetes.io/version:${VERSION}")
  git add "$PROD" "$VERSION_FILE"
  git commit -q -F - <<MSG
ci: promote to prod ${VERSION} (${TAGS})

來源：${PROMOTE_SOURCE_SHA}（${RUN_URL}）。digest 解析、契約實檢、部署門禁已通過。
MSG
  commit="$(git rev-parse HEAD)"
  echo "晉升 commit ${commit:0:7}（base ${base:0:7}，${TAG}）"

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

  validate_tree "$base"

  git tag -f -a "$TAG" "$commit" -F - > /dev/null <<MSG
prod ${VERSION}

上一版：${PROMOTE_LIVE}
映像：${TAGS}
來源：${PROMOTE_SOURCE_SHA}
Run: ${RUN_URL}
MSG

  if [ "$DRY_RUN" = true ]; then
    echo "dry-run：驗證通過。正式執行會把這個 commit 推到 main，並建 annotated tag ${TAG} 與 Release："
    git --no-pager show --stat --format='%h %s' "$commit"
    git --no-pager diff "$base" "$commit" -- "$PROD" "$VERSION_FILE"
    git push --dry-run --atomic origin "${commit}:refs/heads/main" "refs/tags/${TAG}"
    break
  fi
  if git push -q --atomic origin "${commit}:refs/heads/main" "refs/tags/${TAG}"; then
    break
  fi
  git fetch -q origin main
  now="$(git rev-parse origin/main)"
  if [ "$now" = "$base" ]; then
    echo "ERROR: 推送被拒，但 main 沒有前進：多半是權限或 ruleset（main 不能要求 PR 或必要檢查，GITHUB_TOKEN 繞不過；見 docs/github-settings.md）。" >&2
    exit 1
  fi
  if [ "$attempt" -ge "$ATTEMPTS" ]; then
    echo "ERROR: main 在驗證期間又前進了（${ATTEMPTS} 次都是）；prod 沒有變，稍後重跑。" >&2
    exit 1
  fi
  echo "main 在驗證期間前進了（${base:0:7} → ${now:0:7}）：從最新的 main 重做並重新驗證（第 $((attempt + 1))/${ATTEMPTS} 次）。"
  attempt=$((attempt + 1))
done

# GitHub Release 的 description：原生的晉升紀錄與 changelog。
NOTES="$OUT/release-notes.md"
{
  echo "## 晉升 ${TAG}"
  echo
  echo "- 上一版：${PROMOTE_LIVE}"
  echo "- 來源 staging commit：${PROMOTE_SOURCE_SHA}（\`apps/overlays/staging\` 的 \`images:\`）"
  echo "- tag 所在 commit：${commit}"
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
  echo "dry-run：沒有推送任何東西。Release 內容如下："
  cat "$NOTES"
  exit 0
fi
echo "已晉升 ${TAG} @ ${commit:0:7}（上一版 ${PROMOTE_LIVE}）；Argo CD 會改追這個 tag。"
# 交給下一個 step 做晉升後 smoke test；先寫下 tag，Release 沒建成也不影響 smoke test 與自動回退。
printf '%s=%s\n' PROMOTE_TAG "$TAG" >> "$OUT/promote.env"
# tag 已上線，Release 只是紀錄：建不成就警告，不讓這一步失敗而跳過 smoke test。
gh release create "$TAG" --verify-tag --title "$TAG" --notes-file "$NOTES" > /dev/null \
  || echo "::warning title=Release 沒建成::${TAG} 已推送並上線；補建：gh release create ${TAG} --verify-tag --notes-file ${NOTES}"
# 工作樹回到本次 run 的 commit，用它驗證過的腳本。
git checkout -q -f "$PROMOTE_SOURCE_SHA"
