#!/usr/bin/env bash
set -euo pipefail

# 讓後續的 git 以 CI App 的身分推送：GH_TOKEN 是 actions/create-github-app-token 的輸出，APP_SLUG 是它的 app-slug 輸出。
# 用 App 權杖（不是 GITHUB_TOKEN）推的 commit、tag 與開的 PR 才會觸發其他 workflow。
# 權杖一小時過期，長流程（晉升）每個階段各換一次，所以不交給 actions/checkout 的 persist-credentials。
: "${GH_TOKEN:?}" "${APP_SLUG:?}"
credential="$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')"
echo "::add-mask::${credential}"
git config --local http.https://github.com/.extraheader "AUTHORIZATION: basic ${credential}"
git config --local user.name "${APP_SLUG}[bot]"
git config --local user.email "${APP_SLUG}[bot]@users.noreply.github.com"
