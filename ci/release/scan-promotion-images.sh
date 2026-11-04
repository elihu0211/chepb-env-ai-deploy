#!/bin/sh
set -eu

# promote-prod 第 2 步：對要發的確切映像（promote/scan-refs.txt）跑程式碼庫 container-scan 同一套工具與門檻：
# trivy 產生 CycloneDX SBOM，再對 SBOM 套 CVE gate（CRITICAL/HIGH、--ignore-unfixed、VEX、.trivyignore）。
# 判準以程式碼庫 scripts/ci/run-container-scan.sh 為準，改門檻要兩邊一起改。
#
# 與程式碼庫不同處：映像都已存在，一律掃，不看「這次有沒有重建」。
# 循序掃、不要平行：trivy 的 fs cache 是 BoltDB，同時只允許一個 process；backend 與 embedding 共用大型
# layer，循序才吃得到 layer 分析快取（程式碼庫 run-container-scan.sh 檔頭有兩次平行化失敗的紀錄）。
# busybox sh：trivy 映像沒有 bash。

OUT=promote
# shellcheck disable=SC1091
. "$OUT/promote.env"
if [ "${PROMOTE_IMAGES_CHANGED:-false}" != "true" ]; then
  echo "這次沒有新映像，不掃描。"
  exit 0
fi

gate_failed=0
while read -r name ref; do
  sbom="$OUT/sbom-${name}.cdx.json"
  echo "=== SBOM + scan: ${ref} ==="
  # 從 registry pull layer 偶有暫時性連線中斷；只在這一步重試，CVE gate 是本機掃描不重試。
  scan_ok=0
  attempt=1
  while [ "$attempt" -le 3 ]; do
    if trivy image --timeout 12m --scanners vuln --format cyclonedx --output "$sbom" "$ref"; then
      scan_ok=1
      break
    fi
    echo "SBOM 產生第 ${attempt}/3 次失敗：${name}"
    attempt=$((attempt + 1))
    [ "$attempt" -le 3 ] && sleep 5
  done
  if [ "$scan_ok" -ne 1 ]; then
    # 掃不到就無從判斷，fail-closed。
    echo "SBOM 產生失敗：${name}，視為 CVE gate 未通過"
    gate_failed=1
    continue
  fi
  echo "=== CVE gate: ${name} ==="
  trivy sbom --timeout 5m --scanners vuln --severity CRITICAL,HIGH \
    --exit-code 1 --ignore-unfixed \
    --vex "$OUT/chepb.openvex.json" \
    "$sbom" \
    || { echo "CVE gate FAILED: ${name}"; gate_failed=1; }
done < "$OUT/scan-refs.txt"

exit ${gate_failed}
