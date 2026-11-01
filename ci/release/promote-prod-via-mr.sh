#!/usr/bin/env bash
set -uo pipefail

# update-infra-tags.sh prod 呼叫：把已 git add 的 kustomization 變更 push 到獨立
# 分支，開 MR 回 main 後合併——比直接 push main 多一層可審查的 diff／稽核紀錄，
# 且不影響既有的 container-scan CVE 閘門（tag 仍是 update-infra-prod job needs
# 鏈跑完才拿到的確定值，非 registry 輪詢猜測）。
#
# 開 MR／合併全走 git push（含 push option），不呼叫 REST API：merge_requests
# create/merge 端點是否接受 CI_JOB_TOKEN 屬 GitLab job token allowlist、依版本
# 而定，非文件保證支援（本環境實測回 401，這是先前版本用 JOB-TOKEN header 呼叫
# 這兩支 REST API 失敗的根因）。git push 才是 CI_JOB_TOKEN 已證實可用的路徑
# （runner 預設 origin 就帶 CI_JOB_TOKEN，update-infra-staging 長期驗證）；
# 用 push option 開 MR、再直接把同一組 commit push 進 main，GitLab 偵測到 MR
# 來源分支的 commit 已進入目標分支會自動標記該 MR 為 merged（"merged
# manually"）——因此仍留下可審查的 MR 紀錄，只是全程不需要任何 REST API 呼叫，
# 也不需要任何手動維護的 Project/Group Access Token。
#
# 最後一步「push HEAD:main」不是原子操作：pipeline #1817 實測撞過，fetch 之後、
# push 之前 main 被另一支併行合併的 MR 搶先推進，non-fast-forward 被拒。這裡的
# 這組 tag 值是呼叫端算好的確定值（與 main 目前在哪個 commit 無關），所以重試
# 策略是整段重算：reset 到最新 main、用 set-app-image-tags.sh 重新蓋一次同樣的
# tag、重新 commit／push，而不是對舊 commit 做 rebase／cherry-pick。
#
# 這台 project runner 是單一 concurrency、跨 job 重複使用同一份 /builds 工作目錄
# （非每次全新 clone），上一次執行留下的本機分支會讓下一次 `git checkout -b`
# 直接報 "branch already exists" 而非真正重跑——`checkout -B` 改成不論本機是否已
# 有殘留一律強制建立／重置，讓重試與「這是全新 workspace」兩種情境行為一致。
FE_TAG="${1:?Usage: $0 <fe_tag> <bk_tag> <emb_tag> <bm_tag> <pw_tag>}"
BK_TAG="${2:?}"
EMB_TAG="${3:?}"
BM_TAG="${4:?}"
PW_TAG="${5:?}"

KUSTOMIZATION="infra/k8s/apps/overlays/prod/kustomization.yaml"
BRANCH="promote-prod-${CI_PIPELINE_IID}"
TITLE="ci: promote to prod (fe $FE_TAG / bk $BK_TAG / emb $EMB_TAG / bm $BM_TAG / pw $PW_TAG)"
MAX_ATTEMPTS=5
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
START_HEAD="$(git rev-parse HEAD)"

# 任何一種結束方式（成功、重試耗盡、腳本中途出錯）都清掉本機分支，讓下一次
# 執行——不管是同一 job 的重試還是別條 pipeline 重用這個 workspace——都是乾淨
# 起點；遠端分支在成功路徑已明確刪除，這裡只補本機。
#
# 收尾與重試都 detach 到明確的 commit，不碰本機 `main`：同一份 workspace 重用下，
# 本機 main 是某次舊 job 留下的殘影，`git checkout main` 會把整個工作樹換成舊版
# （2026-09-15 呼叫端因此找不到剛合併的 publish-env 腳本）。
cleanup() {
  git checkout -q -f --detach "$START_HEAD" >/dev/null 2>&1 || true
  git branch -D "$BRANCH" >/dev/null 2>&1 || true
}
trap cleanup EXIT

for attempt in $(seq 1 "$MAX_ATTEMPTS"); do
  git checkout -B "$BRANCH" || exit 1
  git commit -m "$TITLE" || exit 1

  git push origin "$BRANCH" \
    -o merge_request.create \
    -o merge_request.target=main \
    -o merge_request.title="$TITLE" \
    -o merge_request.description="Pipeline #${CI_PIPELINE_IID} — ${CI_PIPELINE_URL}" || exit 1

  if git push origin "HEAD:main"; then
    # push option 開的 MR 是透過「外部直接 push 進 target branch」被動標記
    # merged，不是走 GitLab 的合併按鈕／API，remove_source_branch 選項不適用；
    # 改用一般 git push 明確刪除，跟上面兩次 push 走同一條已驗證路徑。
    git push origin --delete "$BRANCH" || true
    echo "已 promote to prod（source branch: $BRANCH）：$TITLE"
    exit 0
  fi

  echo "第 ${attempt}/${MAX_ATTEMPTS} 次 push main 被搶先（non-fast-forward），重算 tag 後重試..." >&2
  git push origin --delete "$BRANCH" >/dev/null 2>&1 || true

  if [ "$attempt" -eq "$MAX_ATTEMPTS" ]; then
    echo "ERROR: push main 重試 ${MAX_ATTEMPTS} 次仍被搶先，放棄 promote（MR 未建立/未合併）。" >&2
    exit 1
  fi

  git fetch origin main
  git checkout -q -f --detach origin/main
  git branch -D "$BRANCH"
  bash "$SCRIPT_DIR/set-app-image-tags.sh" "$KUSTOMIZATION" "$FE_TAG" "$BK_TAG" "$EMB_TAG" "$BM_TAG" "$PW_TAG"
  git add "$KUSTOMIZATION"
  sleep "$((attempt * 3))"
done
