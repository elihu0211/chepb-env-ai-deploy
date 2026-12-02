#!/usr/bin/env bash
set -euo pipefail

# 讓同一個 job 之後的步驟以內建 GITHUB_TOKEN 推送、並以 github-actions[bot] 的身分提交（docs/decisions.md D22）。
# GH_TOKEN 是 `${{ github.token }}`，job 要有 `permissions: contents: write`。
#
# 憑證與提交身分寫進 $GITHUB_ENV：只存在於後續步驟的環境變數，不寫進 .git/config。
# 部署門禁的容器會掛載工作樹，但 docker run 只轉傳它點名的變數，所以容器看不到權杖。
#
# GITHUB_TOKEN 推的 commit 與 tag 不會觸發其他 workflow（GitHub 的設計）：晉升的 commit 不會跑 ci，
# 驗證由 publish-prod-promotion.sh 在推送前自己做。
: "${GH_TOKEN:?}" "${GITHUB_ENV:?}"
credential="$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')"
echo "::add-mask::${credential}"
bot_email='41898282+github-actions[bot]@users.noreply.github.com'
{
  echo "GIT_CONFIG_COUNT=1"
  echo "GIT_CONFIG_KEY_0=http.https://github.com/.extraheader"
  echo "GIT_CONFIG_VALUE_0=AUTHORIZATION: basic ${credential}"
  echo "GIT_AUTHOR_NAME=github-actions[bot]"
  echo "GIT_AUTHOR_EMAIL=${bot_email}"
  echo "GIT_COMMITTER_NAME=github-actions[bot]"
  echo "GIT_COMMITTER_EMAIL=${bot_email}"
} >> "$GITHUB_ENV"
