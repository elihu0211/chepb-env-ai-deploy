#!/usr/bin/env bash
set -euo pipefail

# promote-prod 第 1 步：決定這次要發的內容，並對它跑契約實檢（promote/）。
# prod 追最高版本的 prod/v* tag（docs/decisions.md D5）。
#
# 以本次 run 的 commit（GITHUB_SHA，ci.yml 已對它驗過）為基準，把 staging 的 images: 解析成 digest 寫進 prod
# overlay。映像沒變、但 prod 渲染所讀的目錄與目前上線的 tag 不同時，照樣晉升（清單變更只在晉升時進 prod）。
# 兩者都沒變就不發。digest 只在這裡解析一次：契約實檢與最後推送的是同一組 digest（promote/images.yaml）。
#
# 不掃描映像：掃描由程式碼庫 build 的 container-scan 與本庫的 audit 把關（docs/promote-prod.md「掃描把關在哪裡」、D22）。

OUT=promote
STAGING=apps/overlays/staging/kustomization.yaml
PROD=apps/overlays/prod/kustomization.yaml
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# 映像切換到 ghcr.io 期間（docs/cutover-github.md 階段 E1 之前）不正式晉升：staging 的映像已在 ghcr.io，
# 晉升會把它們釘進 prod，而 prod 的拉取憑證與 base 的映像路徑還在舊 registry。dry-run 唯讀，只警告。
if [ "${PROMOTE_DRY_RUN:-false}" = "true" ]; then
  python3 "$HERE/../scripts/_cutover.py" --require-complete || echo "::warning title=映像切換未完成::dry-run 照跑；正式晉升會被擋下（見上）"
else
  python3 "$HERE/../scripts/_cutover.py" --require-complete
fi

mkdir -p "$OUT"
env_out() { printf '%s=%s\n' "$1" "$2" >> "$OUT/promote.env"; }
: > "$OUT/promote.env"
# dry-run（workflow input dry_run）：照常驗證與渲染，印出將推送的內容與將建的 tag，但不推送、不建 tag。
env_out PROMOTE_DRY_RUN "${PROMOTE_DRY_RUN:-false}"
env_out PROMOTE_SOURCE_SHA "${GITHUB_SHA:?}"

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
  echo "prod 已是 ${live} 的內容，staging 的映像也相同：不需晉升。"
  exit 0
fi
git diff -- "$PROD" | tee "$OUT/prod-images.diff"

# 契約實檢（清單 lint，不是安全邊界）：CONTRACT_OVERLAYS 含 prod，驗這次要發的清單與它引用的 backend digest（GHCR_TOKEN）。
python3 ci/scripts/check-app-deploy-contract.py

[ "$images_changed" = "true" ] || echo "映像與 ${live} 相同，這次只發清單變更。"
# 下一步會 checkout 別的 commit，工作樹回到本次 run 的 commit。
git checkout -q -- "$PROD"
cat "$OUT/promote.env"
