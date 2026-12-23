#!/usr/bin/env bash
# staging WAF 的稽核日誌不得留下登入憑證：用部署的同一張映像、環境變數與規則檔起一個 WAF，經它送帶假憑證的
# 請求，再檢查容器的全部輸出（稽核日誌、error log、access log）。設定有沒有效只有實跑才看得出來，
# 升版映像後也要重驗。各案例與判準在 probe.py。
#
# 同一個 WAF 另驗上傳：檔案完整到後端、各路徑的本體上限正確，請求結束後（含超過上限與中途斷線）檔案不留在
# 容器裡。
#
# 用法：bash tests/waf/run.sh          （需要 docker；除了拉映像不連外，不碰任何叢集）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=ci/tool-images.env
. "$ROOT/ci/tool-images.env"

WORK="$(mktemp -d)"
NET="waf-audit-$$"
cleanup() {
  docker rm -f "$NET-waf" "$NET-backend" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

tool() { # 在工具映像裡跑；$WORK 掛在 /out
  docker run --rm -i --user "$(id -u):$(id -g)" --env HOME=/tmp --network "$NET" \
    --volume "$ROOT:/work:ro" --volume "$WORK:/out" --workdir /work "$IMG_ALPINE_K8S" "$@"
}

docker network create "$NET" >/dev/null
tool sh -c 'kubectl kustomize apps/overlays/staging/waf | python3 tests/waf/probe.py extract /out'

# 後端的網路別名沿用部署的 BACKEND 主機名，WAF 的設定才能原封不動。
docker run --detach --name "$NET-backend" --network "$NET" --network-alias "$(cat "$WORK/backend-host")" \
  --volume "$ROOT:/work:ro" "$IMG_ALPINE_K8S" python3 /work/tests/waf/probe.py backend >/dev/null
docker run --detach --name "$NET-waf" --network "$NET" --network-alias waf \
  --user "$(cat "$WORK/user")" --cap-drop ALL --security-opt no-new-privileges \
  --env-file "$WORK/env" --volume "$WORK/rules.conf:$(cat "$WORK/rules-path"):ro" \
  "$(cat "$WORK/image")" >/dev/null

tool python3 tests/waf/probe.py send waf || { docker logs "$NET-waf" 2>&1 | tail -20; exit 1; }
tool python3 tests/waf/probe.py upload waf || { docker logs "$NET-waf" 2>&1 | grep -v '^{"transaction"' | tail -20; exit 1; }
# 檔案在回應送出後才刪，所以等幾秒；仍在的就是不會有人清的。
for _ in 1 2 3 4 5; do
  # shellcheck disable=SC2016  # 變數在容器裡展開
  kept="$(docker exec "$NET-waf" sh -c 'find "$MODSEC_UPLOAD_DIR" "$MODSEC_TMP_DIR" -type f -printf "%s %p\n"')"
  [ -n "$kept" ] || break
  sleep 1
done
[ -z "$kept" ] || { echo "✗ 上傳的檔案留在 WAF 容器裡（位元組數、路徑）："; echo "$kept"; exit 1; }
docker stop "$NET-waf" >/dev/null
docker logs "$NET-waf" >"$WORK/stdout" 2>"$WORK/stderr"
tool python3 tests/waf/probe.py check /out/stdout /out/stderr
