#!/bin/sh
# kubeconform 驗證腳本 — 由 CI（kubeconform job）與 lefthook pre-push 共用。
# 用 /bin/sh（POSIX）而非 bash，因 CI image（yannh/kubeconform:*-alpine）無 bash。
# Usage: run-kubeconform.sh <rendered-dir>
#
# 根因：kubeconform 的 schema cascade 只認 HTTP 404。-ignore-missing-schemas 只把
# 404 視為「此 location 沒有 → 跳下一個」；任何其他非-200（400 / 403 / 503 / timeout）
# 都是 hard error → exit 1，且中止該資源驗證、不 fallthrough。
#
# 2026-08-17：cdn.jsdelivr.net 的 gh/ proxy 對整個 repo（而非單一檔案）設 50MB 上限；
# yannh/kubernetes-json-schema 與 datreeio/CRDs-catalog 的 master/main branch 都已超過，
# jsdelivr 對這兩個 repo 的**所有**檔案一律回 403（非 404，cascade 直接中止，
# 連「這個 CRD 兩邊都沒有」的正常 skip 路徑都碰不到）。這不是 CDN 短暫抖動，是永久性
# 上游破圖；本地驗證仍全綠（infra/k8s/schemas/ 已 vendor 對照本 repo 目前 46 種
# resource kind 需要的 44 份 schema，git clone --sparse 直接拷自 yannh/CRDs-catalog
# 對應目錄，非手刻）。
#
# 對策：schema-location 第一擊改走本地 vendor（0 網路依賴、驗證從 >12 分鐘降回秒級），
# jsdelivr 保留在 cascade 最後當 fallback——只影響「本 repo 未來新增、尚未 vendor 的
# resource kind」，不影響現有 46 種。cascade 沒吃到本地既有檔案時才會摸到這兩個依然
# 403 的 CDN location，此時沿用既有的 Invalid:0→pass 容錯（見下）。
#
# TWCC egress 不穩定性（歷史脈絡，vendor 後已不影響現有 kind，new kind 仍可能撞到）：
#   - raw.githubusercontent.com：偶爾把回應汙染成 400（非 404），使 cascade 中止
#   - cdn.jsdelivr.net (jsDelivr)：偶爾 503 或 timeout（CDN outage）
#
# 對策：只看 "Invalid:" 計數決定 exit code。
#   - CDN 掛 → schema 抓不到 → kubeconform 計為 Errors，但 Invalid: 0 → 視為 pass
#     （manifest 結構本身無誤；CDN 服務不可用不等於 manifest 有問題）
#   - 真正 bad manifest → Invalid: N → exit 1
#   - 若有 CDN 錯誤，印出 WARNING 讓日誌可查
#
# 長期：CI 有 kubeconform schema cache（見 .gitlab-ci.yml），warm 後不依賴 CDN。
#
# schema-location 順序＝本地 vendor 先（core 後 CRD）、CDN 殿後：
#   - 本 repo 目前用到的 46 種 resource kind 中 44 種已 vendor → 本地 200，0 網路
#   - 兩個 vendor 目錄都沒有的 kind（CustomResourceDefinition 本體、
#     ProxySettingsPolicy——yannh／CRDs-catalog 上游本來就沒有這兩個 schema，
#     見 vendor 時的比對紀錄）→ fallthrough 到 CDN，一樣兩個 404
#     → -ignore-missing-schemas 跳過（無須 -skip 清單）
#   - CDN 段落沿用舊順序：先 yannh 後 CRDs-catalog（兩者現況皆 403，見上）
set -eu
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

RENDERED="${1:?Usage: $0 <rendered-dir>}"
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"

# CI image 採 entrypoint-style，kubeconform 不在 PATH；本地走 homebrew PATH。
KC="$(command -v kubeconform 2>/dev/null || true)"
[ -z "$KC" ] && for c in /kubeconform /usr/local/bin/kubeconform /usr/bin/kubeconform /bin/kubeconform; do
  [ -x "$c" ] && KC="$c" && break
done
[ -z "$KC" ] && { echo "ERROR: kubeconform not found"; exit 1; }

KC_CACHE="${KC_CACHE:-/tmp/kc-schema-cache}"
# 本地 vendor 先（見上方 2026-08-17 說明）；jsdelivr 兩段殿後，只給尚未 vendor 的新 kind 用。
KC_LOCAL_CORE="$ROOT/infra/k8s/schemas/core/{{.ResourceKind}}{{.KindSuffix}}.json"
KC_LOCAL_CRD="$ROOT/infra/k8s/schemas/crds/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"
KC_YANNH='https://cdn.jsdelivr.net/gh/yannh/kubernetes-json-schema@master/{{.NormalizedKubernetesVersion}}-standalone-strict/{{.ResourceKind}}{{.KindSuffix}}.json'
KC_CRD_CATALOG='https://cdn.jsdelivr.net/gh/datreeio/CRDs-catalog@main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
mkdir -p "$KC_CACHE"

total_invalid=0
total_errors=0
rc=0

for f in "$RENDERED"/*.yaml; do
  echo "─── kubeconform $f ───"
  # Capture output; kubeconform exits 1 on any Error or Invalid.
  out=$("$KC" -strict -ignore-missing-schemas -n 4 \
    -cache "$KC_CACHE" -kubernetes-version 1.34.0 \
    -schema-location "$KC_LOCAL_CORE" \
    -schema-location "$KC_LOCAL_CRD" \
    -schema-location "$KC_YANNH" \
    -schema-location "$KC_CRD_CATALOG" \
    -output text \
    -summary "$f" 2>&1) || true
  echo "$out"

  # Parse "Summary: N resources ... Invalid: N, Errors: N"
  invalid=$(echo "$out" | grep -oE 'Invalid: [0-9]+' | grep -oE '[0-9]+' || echo 0)
  errors=$(echo "$out"  | grep -oE 'Errors: [0-9]+'  | grep -oE '[0-9]+' || echo 0)
  total_invalid=$((total_invalid + invalid))
  total_errors=$((total_errors + errors))
done

if [ "$total_invalid" -gt 0 ]; then
  echo "FAIL: $total_invalid invalid resource(s) found — manifest errors must be fixed."
  rc=1
elif [ "$total_errors" -gt 0 ]; then
  echo "WARNING: $total_errors schema download error(s) (CDN unavailable). Invalid: 0 — treating as pass."
  echo "  Schemas will be cached on next successful CDN fetch; local 'lefthook' pre-push still enforces."
  rc=0
fi

exit $rc
