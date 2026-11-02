#!/usr/bin/env bash
set -euo pipefail

# 發布環境部署指標 tag deploy/<env>：ArgoCD 的 chepb-apps-<env> 追的是這個 tag，不是 main。
#
# 為什麼不追 main：main 同時裝著程式碼與 manifest，MR 一合併 manifest 就立即生效，映像
# tag 卻要等這條 pipeline build 完才寫回。同時改「infra 設定形狀」與「讀它的程式」的 MR
# 因此必定出一段新設定＋舊映像的窗口（2026-09-15 refactor/config-single-source：新
# ConfigMap 拿掉 neo4j_labels（Neo4j 已退役）、舊映像照讀 → KeyError → staging 與 prod 雙雙 CrashLoop）。
# 反過來，prod 追 main 也讓任何 manifest 改動繞過 update-infra-prod 這道 promote 閘門。
#
# 為什麼指標是 tag 而不是分支：
# - GitLab 的「您推送了 … 建立合併請求」橫幅只針對分支的 push 事件（PushEvent#last_push_to_non_root?
#   要求 branch?），tag 推送不會出現。分支指標由人類觸發的 job 用 CI_JOB_TOKEN 推，橫幅必然出現在
#   觸發者身上；過去為了遮它維護一顆 Maintainer 權限的 PAT，改成 tag 之後不需要任何推送用令牌。
# - Argo CD 官方支援 tag 追蹤：把 tag 重新指向另一個 commit 就是 redeploy（Tag Tracking）。
# - 更動既有 tag 需要 admin_tag（Maintainer 以上），Developer 移不動，保護強度與原本的分支保護相同。
#   刻意不設成 protected tag：GitLab 規定 protected tag 不能被更新、且只能用網頁介面刪除。
# - 推送用 runner 預設 origin 的 CI_JOB_TOKEN（專案設定 Allow Git push requests to the repository），
#   權限等同啟動 job 的人；Developer 觸發會明確失敗，不會靜默改用別的身分。
#
# tag 指向的 commit 內容：本 pipeline 來源 commit（CI_COMMIT_SHA）的樹＋本 pipeline 建出的映像 tag。
# 不能用最新 main 當基底——那正是舊 update-infra-tags.sh 的 deploy commit 會做的事，
# 中間若有別支 MR 合併，照樣是「別人的 manifest＋這次的映像」。唯一的例外是緊接在來源
# commit 之後、由 CI 機器人（.update-infra-common 的 git identity）推上 main 的 commit：
# kc digest pin、SealedSecret reseal、tag 紀錄都是這個 commit 的衍生產物，一併帶進來；
# 遇到第一個非機器人 commit 就停，那支 MR 由它自己的 pipeline 發布。
#
# tag 只由 CI 寫入、每次移到新的 commit（force-with-lease，單次原子更新），歷史不線性是預期行為；
# 追溯請看 commit trailer 的 Source-Commit／Pipeline-Id。
#
# Usage: publish-env-tag.sh <staging|prod> <fe_tag> <bk_tag> <emb_tag> <bm_tag> <pw_tag>

ENV_NAME="${1:?Usage: $0 <staging|prod> <fe_tag> <bk_tag> <emb_tag> <bm_tag> <pw_tag>}"
FE_TAG="${2:?fe tag}"
BK_TAG="${3:?bk tag}"
EMB_TAG="${4:?emb tag}"
BM_TAG="${5:?bm tag}"
PW_TAG="${6:?pw tag}"
SOURCE_SHA="${CI_COMMIT_SHA:?}"
PIPELINE_ID="${CI_PIPELINE_ID:?}"
CI_EMAIL="gitlab-ci@${CI_SERVER_HOST:?}"
TAG="deploy/${ENV_NAME}"
REF="refs/tags/${TAG}"
TRACK="refs/remotes/origin/deploy-${ENV_NAME}"
KUSTOMIZATION="infra/k8s/apps/overlays/${ENV_NAME}/kustomization.yaml"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ORIG_REF="$(git symbolic-ref -q --short HEAD || git rev-parse HEAD)"
trap 'git checkout -q "$ORIG_REF" >/dev/null 2>&1 || true' EXIT

# ── 目前部署中的 tag：取得 lease，並擋掉晚到的舊 pipeline ──────────────────────────
LEASE=""
if git ls-remote --exit-code --tags origin "$REF" >/dev/null; then
  git fetch -q --depth=1 origin "+${REF}:${TRACK}"
  LEASE="$(git rev-parse "$TRACK")"
  DEPLOYED_PIPELINE="$(git log -1 --format='%(trailers:key=Pipeline-Id,valueonly)' "$LEASE" | tr -d '[:space:]')"
  # staging 自動部署，舊 pipeline 晚跑完不可蓋掉新版；prod 是人按的 promote，
  # 按舊 pipeline 就是刻意回滾，照做。
  if [ "$ENV_NAME" = "staging" ] && [ -n "$DEPLOYED_PIPELINE" ] && [ "$DEPLOYED_PIPELINE" -gt "$PIPELINE_ID" ]; then
    echo "${TAG} 已是較新的 pipeline #${DEPLOYED_PIPELINE}，本 pipeline #${PIPELINE_ID} 不覆蓋。"
    exit 0
  fi
fi

# ── 基底：來源 commit＋緊接其後的 CI 機器人 commit ──────────────────────────────
git cat-file -e "${SOURCE_SHA}^{commit}" 2>/dev/null || git fetch -q --depth=1 origin "$SOURCE_SHA"
SOURCE_TIME="$(git log -1 --format=%ct "$SOURCE_SHA")"
# 往前多抓一天，容忍 committer 時鐘偏差；只需要涵蓋 SOURCE_SHA..main 這一段。
git fetch -q --shallow-since="$((SOURCE_TIME - 86400)) +0000" origin "+refs/heads/main:refs/remotes/origin/main"

BASE="$SOURCE_SHA"
if git merge-base --is-ancestor "$SOURCE_SHA" origin/main; then
  for c in $(git rev-list --first-parent --reverse "${SOURCE_SHA}..origin/main"); do
    [ "$(git log -1 --format=%ae "$c")" = "$CI_EMAIL" ] || break
    BASE="$c"
  done
else
  echo "WARN: ${SOURCE_SHA} 不在 origin/main 上（force-push？），只以來源 commit 為基底。" >&2
fi

git checkout -q --detach "$BASE"
bash "$SCRIPT_DIR/set-app-image-tags.sh" "$KUSTOMIZATION" "$FE_TAG" "$BK_TAG" "$EMB_TAG" "$BM_TAG" "$PW_TAG"
git add "$KUSTOMIZATION"
git commit -q --allow-empty -F - <<EOF
ci: publish ${TAG} (src ${SOURCE_SHA:0:9} / fe ${FE_TAG} / bk ${BK_TAG} / emb ${EMB_TAG} / bm ${BM_TAG} / pw ${PW_TAG})

Source-Commit: ${SOURCE_SHA}
Base-Commit: ${BASE}
Pipeline-Id: ${PIPELINE_ID}
EOF

if [ -n "$LEASE" ] && [ "$(git rev-parse 'HEAD^{tree}')" = "$(git rev-parse "${LEASE}^{tree}")" ]; then
  echo "${TAG} 內容未變（${BASE:0:9}），不推送，避免無謂的 ArgoCD 比對。"
  exit 0
fi

# 不用 GitLab 內建 [skip ci]／-o ci.skip：官方仍會留下 0-job 的 skipped 流水線洗版。
# bot author（chepb-ci）由 workflow.rules when: never 兜底，根本不建立紀錄。
git push -q --force-with-lease="${REF}:${LEASE}" origin "HEAD:${REF}"
echo "已發布 ${TAG} ← $(git rev-parse --short HEAD)（base ${BASE:0:9}，來源 ${SOURCE_SHA:0:9}）"
