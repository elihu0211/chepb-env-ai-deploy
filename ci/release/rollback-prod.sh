#!/usr/bin/env bash
set -euo pipefail

# rollback-prod：回到目前上線內容所屬那次發版的前一次發版。在那個 commit 上建一個更高 patch 的 prod/v* tag
# （roll-forward），Argo CD 追最高版本，建 tag 即生效。不移動、不刪除任何既有 tag（protected tag prod/*）。
# 版號規則見 ci/release/prod_tags.py 與 docs/release-prod.md。CI_JOB_TOKEN 的身分是按下 rollback-prod 的人。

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
echo "已回退：${tag} = ${target} 的內容（回退前 ${live}）；Argo CD 會改追這個 tag。"
