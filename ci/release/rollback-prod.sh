#!/usr/bin/env bash
set -euo pipefail

# rollback-prod：回到目前上線內容所屬那次晉升的前一次晉升。在那個 commit 上建一個更高 patch 的 prod/v* tag
# （roll-forward），Argo CD 追最高版本，建 tag 即生效。不移動、不刪除任何既有 tag（protected tag prod/*）。
# 版號規則見 ci/release/prod_tags.py 與 docs/promote-prod.md。CI_JOB_TOKEN 的身分是按下 rollback-prod 的人。
# 建好 tag 後一併建 GitLab Release（gitlab-release.sh）。
# 用法：rollback-prod.sh [<要回去的 tag>]。省略＝回到目前內容所屬晉升的前一次晉升；晉升後 smoke test 的自動回退
# 明確帶晉升前正在上線的 tag（verify-prod-promotion.sh）：手動回退過再晉升時，「前一次晉升」可能就是當初被退掉的壞版本。
# 版本標籤 app.kubernetes.io/version 是內容所屬那次晉升的版本，已在回到的 commit 裡（promote-prod 寫入）；
# 回退不產生新的標籤值，prod 上顯示的是被回到的那一版。

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TO="${1:-}"
read -r tag commit target label < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$HERE/prod_tags.py" rollback ${TO:+--to "$TO"})
read -r live _ < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$HERE/prod_tags.py" current)
git fetch -q --depth=1 origin "refs/tags/${target}:refs/tags/${target}"
# 回到的 commit 裡的版本標籤必須就是它所屬那次晉升的版本（回退 tag 的內容是原晉升的，早於版本標籤的晉升沒有這個檔）。
shown="$(git show "${target}^{commit}:apps/overlays/prod/version/kustomization.yaml" 2>/dev/null | sed -n 's|^ *app.kubernetes.io/version: ||p' || true)"
[ -z "$shown" ] || [ "$shown" = "${label#prod/}" ] || { echo "ERROR: ${target} 的版本標籤是 ${shown}，應為 ${label#prod/}" >&2; exit 1; }
shown="${shown:-（該版本早於版本標籤，無）}"
git tag -a "$tag" "${target}^{commit}" -F - <<MSG
prod ${tag#prod/}（回退）

回到：${target}（$commit）
回退前：${live}
app.kubernetes.io/version：${shown}
Pipeline: ${CI_PIPELINE_URL:?}
MSG
git push -q origin "refs/tags/${tag}"
NOTES="$(mktemp)"
{
  echo "## 回退 ${tag}"
  echo
  echo "- 回到：${target}（${commit}）"
  echo "- 回退前：${live}"
  echo "- app.kubernetes.io/version：${shown}"
  echo "- Pipeline：${CI_PIPELINE_URL}"
  echo
  echo "### 映像"
  echo
  git show "${target}^{commit}:apps/overlays/prod/kustomization.yaml" > "${NOTES}.k"
  python3 "$HERE/promote-images.py" --table "${NOTES}.k"
} > "$NOTES"
bash "$HERE/gitlab-release.sh" "$tag" "$NOTES"
echo "已回退：${tag} = ${target} 的內容（回退前 ${live}）；Argo CD 會改追這個 tag。"
