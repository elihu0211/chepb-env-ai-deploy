#!/usr/bin/env bash
set -euo pipefail

# rollback-prod：回到目前上線內容所屬那次晉升的前一次晉升。在那個 commit 上建一個更高 patch 的 prod/v* tag
# （roll-forward），Argo CD 追最高版本，建 tag 即生效。不移動、不刪除任何既有 tag（protected tag prod/*）。
# 版號規則見 ci/release/prod_tags.py 與 docs/promote-prod.md。CI_JOB_TOKEN 的身分是按下 rollback-prod 的人。
# 建好 tag 後一併建 GitLab Release（gitlab-release.sh）。

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
read -r tag commit target < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$HERE/prod_tags.py" rollback)
read -r live _ < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$HERE/prod_tags.py" current)
git fetch -q --depth=1 origin "refs/tags/${target}:refs/tags/${target}"
git tag -a "$tag" "${target}^{commit}" -F - <<MSG
prod ${tag#prod/}（回退）

回到：${target}（$commit）
回退前：${live}
Pipeline: ${CI_PIPELINE_URL:?}
MSG
git push -q origin "refs/tags/${tag}"
NOTES="$(mktemp)"
{
  echo "## 回退 ${tag}"
  echo
  echo "- 回到：${target}（${commit}）"
  echo "- 回退前：${live}"
  echo "- Pipeline：${CI_PIPELINE_URL}"
  echo
  echo "### 映像"
  echo
  git show "${target}^{commit}:apps/overlays/prod/kustomization.yaml" > "${NOTES}.k"
  python3 "$HERE/promote-images.py" --table "${NOTES}.k"
} > "$NOTES"
bash "$HERE/gitlab-release.sh" "$tag" "$NOTES"
echo "已回退：${tag} = ${target} 的內容（回退前 ${live}）；Argo CD 會改追這個 tag。"
