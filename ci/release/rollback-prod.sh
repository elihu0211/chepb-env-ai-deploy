#!/usr/bin/env bash
set -euo pipefail

# rollback-prod：回到目前上線內容所屬那次晉升的前一次晉升。在那個 commit 上建一個更高 patch 的 prod/v* tag
# （roll-forward），Argo CD 追最高版本，建 tag 即生效。不移動、不刪除任何既有 tag（tag ruleset prod/*：禁止更新與刪除）。
# 版號規則見 ci/release/prod_tags.py 與 docs/promote-prod.md。需要環境變數 GH_TOKEN（內建 GITHUB_TOKEN，contents: write）、
# RUN_URL，以及 git 的推送憑證與提交身分（ci/release/ci-git-auth.sh 寫進 $GITHUB_ENV）。
# 建好 tag 後一併建 GitHub Release。
# 用法：rollback-prod.sh [<要回去的 tag>]。省略＝回到目前內容所屬晉升的前一次晉升；晉升後 smoke test 的自動回退
# 明確帶晉升前正在上線的 tag（verify-prod-promotion.sh）：手動回退過再晉升時，「前一次晉升」可能就是當初被退掉的壞版本。
# ROLLBACK_DRY_RUN=true：只印出會建什麼，不建 tag 與 Release。
# 版本標籤 app.kubernetes.io/version 是內容所屬那次晉升的版本，已在回到的 commit 裡（promote-prod 寫入）；
# 回退不產生新的標籤值，prod 上顯示的是被回到的那一版。

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TO="${1:-}"
read -r tag commit target label < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$HERE/prod_tags.py" rollback ${TO:+--to "$TO"})
read -r live _ < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$HERE/prod_tags.py" current)
git fetch -q --depth=1 origin "refs/tags/${target}:refs/tags/${target}"
# 回到的 commit 裡的版本標籤必須就是它所屬那次晉升的版本（回退 tag 的內容是原晉升的，早於版本標籤的晉升沒有這個檔）。
shown="$(git show "${target}^{commit}:apps/overlays/prod/version/kustomization.yaml" 2>/dev/null | sed -n 's|^ *app.kubernetes.io/version: ||p' || true)"
# label 是 `-`＝回到的是 hotfix（它的 commit 不是任何晉升的 commit）：版本標籤是它基底那次晉升的版本，
# 以 commit 內的檔案為準，且必須是已存在的晉升 tag。
if [ "$label" = "-" ] && [ -n "$shown" ]; then
  git ls-remote --exit-code --tags origin "refs/tags/prod/${shown}" > /dev/null \
    || { echo "ERROR: ${target}（hotfix）的版本標籤是 ${shown}，但沒有 prod/${shown} 這個晉升 tag" >&2; exit 1; }
  label="prod/${shown}"
fi
[ -z "$shown" ] || [ "$shown" = "${label#prod/}" ] || { echo "ERROR: ${target} 的版本標籤是 ${shown}，應為 ${label#prod/}" >&2; exit 1; }
shown="${shown:-（該版本早於版本標籤，無）}"
if [ "${ROLLBACK_DRY_RUN:-false}" = true ]; then
  echo "dry-run：會建 ${tag} @ ${commit}（回到 ${target}，回退前 ${live}，版本標籤 ${shown}）。"
  exit 0
fi
git tag -a "$tag" "${target}^{commit}" -F - <<MSG
prod ${tag#prod/}（回退）

回到：${target}（$commit）
回退前：${live}
app.kubernetes.io/version：${shown}
Run: ${RUN_URL:?}
MSG
git push -q origin "refs/tags/${tag}"
NOTES="$(mktemp)"
{
  echo "## 回退 ${tag}"
  echo
  echo "- 回到：${target}（${commit}）"
  echo "- 回退前：${live}"
  echo "- app.kubernetes.io/version：${shown}"
  echo "- Run：${RUN_URL}"
  echo
  echo "### 映像"
  echo
  git show "${target}^{commit}:apps/overlays/prod/kustomization.yaml" > "${NOTES}.k"
  python3 "$HERE/promote-images.py" --table "${NOTES}.k"
} > "$NOTES"
gh release create "$tag" --verify-tag --title "$tag" --notes-file "$NOTES" > /dev/null
echo "已回退：${tag} = ${target} 的內容（回退前 ${live}）；Argo CD 會改追這個 tag。"
