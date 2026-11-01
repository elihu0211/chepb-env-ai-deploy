#!/usr/bin/env bash
set -euo pipefail

# 把 app 映像的內容 tag 一次寫進某個 overlay 的 kustomization（set-image-tag.sh 逐個呼叫）。
#
# 為什麼獨立一支：update-infra-tags.sh、promote-prod-via-mr.sh（重試時重算）、publish-env-tag.sh
# 三處都要「把這組 tag 蓋上去」，原本各自貼了一份逐行呼叫。新增映像時要三處同步改，漏一處
# 就是部署出來少一個 tag 卻沒人發現。集中在這裡，之後加映像只改這一處與呼叫端的參數。
#
# Usage: set-app-image-tags.sh <kustomization.yaml> <fe_tag> <bk_tag> <emb_tag> <bm_tag> <pw_tag>

KUSTOMIZATION="${1:?Usage: $0 <kustomization.yaml> <fe_tag> <bk_tag> <emb_tag> <bm_tag> <pw_tag>}"
FE_TAG="${2:?fe tag}"
BK_TAG="${3:?bk tag}"
EMB_TAG="${4:?emb tag}"
BM_TAG="${5:?bm tag}"
PW_TAG="${6:?pw tag}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

bash "$HERE/set-image-tag.sh" "$KUSTOMIZATION" "frontend"     "$FE_TAG"
bash "$HERE/set-image-tag.sh" "$KUSTOMIZATION" "backend"      "$BK_TAG"
bash "$HERE/set-image-tag.sh" "$KUSTOMIZATION" "embedding"    "$EMB_TAG"
bash "$HERE/set-image-tag.sh" "$KUSTOMIZATION" "basemap"      "$BM_TAG"
bash "$HERE/set-image-tag.sh" "$KUSTOMIZATION" "parse-worker" "$PW_TAG"
