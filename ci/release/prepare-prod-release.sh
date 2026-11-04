#!/usr/bin/env bash
set -euo pipefail

# release-prod 第 1 步：決定這次要發的內容，對它跑契約實檢，備妥 container scan 的映像清單與豁免檔（promote/）。
# prod 追最高版本的 prod/v* tag（docs/decisions.md D5）。
#
# 以本 pipeline 的 commit（CI_COMMIT_SHA，已過 validate）為基準，把 staging 的 images: 解析成 digest 寫進 prod
# overlay。映像沒變、但 prod 渲染所讀的目錄與目前上線的 tag 不同時，照樣發版（清單變更只在發版時進 prod）。
# 兩者都沒變就不發。digest 只在這裡解析一次：掃描、契約實檢與最後合併的是同一組 digest（promote/images.yaml）。
#
# 掃描豁免（.trivyignore、security/vex/chepb.openvex.json）屬程式碼庫的掃描豁免治理，取程式碼庫 main：
# 每筆豁免自帶範圍（VEX 綁帶版本的 PURL；.trivyignore 強制 exp:），不會像契約那樣與映像版本錯位。

OUT=promote
STAGING=apps/overlays/staging/kustomization.yaml
PROD=apps/overlays/prod/kustomization.yaml
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p "$OUT"
env_out() { printf '%s=%s\n' "$1" "$2" >> "$OUT/promote.env"; }
: > "$OUT/promote.env"
# 演練（release-prod-rehearsal）：照常開 MR、設 auto-merge、跑 pipeline，但 MR 是 draft、不會合併，也不建 prod tag。
env_out PROMOTE_REHEARSAL "${PROMOTE_REHEARSAL:-false}"
env_out PROMOTE_SOURCE_SHA "${CI_COMMIT_SHA:?}"

rc=0
python3 "$HERE/promote-images.py" "$STAGING" "$PROD" || rc=$?
case "$rc" in
  0) images_changed=true ;;
  3) images_changed=false ;;
  *) exit "$rc" ;;
esac
env_out PROMOTE_IMAGES_CHANGED "$images_changed"
# 釘好 digest 的 images: 單獨存一份：publish 在最新 main 上套用它，不重新解析。
sed -n '/^images:$/,$p' "$PROD" > "$OUT/images.yaml"

# 與目前上線的 tag 比 prod 渲染所讀的目錄（staging overlay 不算：Image Updater 一直在改它；clusters/prod 算：
# prod 的 chepb-root 也追 tag）。
read -r live live_commit < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$HERE/prod_tags.py" current)
git fetch -q --depth=1 origin "refs/tags/${live}:refs/tags/${live}"
changed=$images_changed
for d in apps/base apps/components apps/overlays/prod infrastructure/base infrastructure/overlays/prod components clusters/base clusters/prod; do
  [ "$(git rev-parse -q --verify "${live_commit}:${d}" || true)" = "$(git rev-parse -q --verify "HEAD:${d}" || true)" ] || changed=true
done
env_out PROMOTE_CHANGED "$changed"
env_out PROMOTE_LIVE "$live"
if [ "$changed" != "true" ]; then
  echo "prod 已是 ${live} 的內容，staging 的映像也相同：不需發版。"
  exit 0
fi
git diff -- "$PROD" | tee "$OUT/prod-images.diff"

# 契約實檢（清單 lint，不是安全邊界）：CONTRACT_OVERLAYS 含 prod，驗這次要發的清單與它引用的 backend digest。
python3 ci/scripts/check-app-deploy-contract.py

if [ "$images_changed" = "true" ]; then
  python3 "$HERE/promote-images.py" --scan-refs "$PROD" > "$OUT/scan-refs.txt"
  APP_REPO="${APP_REPO:-https://gitlab-ci-token:${CI_JOB_TOKEN:?}@gitlab.com/thuaisse-lab/chepb-1150011621.git}"
  EXEMPT="$(mktemp -d)"
  git clone -q --depth 1 --filter=blob:none --sparse "$APP_REPO" "$EXEMPT"
  git -C "$EXEMPT" sparse-checkout set --no-cone /.trivyignore /security/vex/chepb.openvex.json
  cp "$EXEMPT/.trivyignore" "$EXEMPT/security/vex/chepb.openvex.json" "$OUT/"
  env_out PROMOTE_EXEMPTIONS_SHA "$(git -C "$EXEMPT" rev-parse HEAD)"
  rm -rf "$EXEMPT"
  cat "$OUT/scan-refs.txt"
else
  echo "映像與 ${live} 相同，這次只發清單變更，不掃描。"
fi
# 下一步會 checkout 別的 commit，工作樹回到本 pipeline 的 commit。
git checkout -q -- "$PROD"
cat "$OUT/promote.env"
