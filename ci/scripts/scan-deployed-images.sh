#!/bin/sh
# 逐張掃 $1 清單內的映像（CRITICAL/HIGH、略過尚無修復版本者），報告寫到 trivy-deployed-images/。
#
# 結束碼：0 全部乾淨；1 有未豁免的可修復漏洞；2 有映像掃不起來（拉取失敗等，視為掃描本身壞掉）。
# 循序執行：trivy 的 cache 一次只允許一個 process 存取。
# 豁免：TRIVY_IGNOREFILE 指到的檔案（CI 設定）；本庫目前沒有第三方映像的 CVE 豁免，檔案不存在就是不豁免。
#
# 自測：sh ci/scripts/scan-deployed-images.sh --selftest（以假的 trivy 驗結束碼對應）
set -eu

scan() { # scan <清單> <輸出目錄>
  list="$1"
  outdir="$2"
  mkdir -p "$outdir"
  vuln=0
  broken=0
  while IFS= read -r img; do
    [ -n "$img" ] || continue
    report="$outdir/$(echo "$img" | tr '/:@' '___').json"
    echo "=== $img ==="
    rc=0
    trivy image --timeout 10m --scanners vuln --severity CRITICAL,HIGH --ignore-unfixed \
      --exit-code 1 --format json --output "$report" "$img" || rc=$?
    if [ "$rc" -eq 0 ]; then
      echo "OK"
      continue
    fi
    if [ "$rc" -eq 1 ] && [ -s "$report" ]; then
      # 報告已寫出：把命中的 CVE 摘要印進 job log，免得要下載 artifact 才看得到。
      trivy convert --format table --severity CRITICAL,HIGH "$report" || true
      vuln=1
    else
      echo "掃描失敗（exit ${rc}）：$img"
      broken=1
    fi
  done <"$list"
  # 掃不起來比掃出問題更該處理，所以 2 優先。
  [ "$broken" -eq 0 ] || return 2
  return "$vuln"
}

if [ "${1:-}" = "--selftest" ]; then
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  mkdir "$tmp/bin"
  # 假 trivy：映像名含 clean→0；含 vuln→寫報告、exit 1；含 broken→exit 1 但不寫報告（拉取失敗）；convert 一律成功。
  cat >"$tmp/bin/trivy" <<'FAKE'
#!/bin/sh
[ "$1" = "convert" ] && exit 0
out=""; img=""
while [ $# -gt 0 ]; do
  case "$1" in --output) out="$2"; shift ;; esac
  img="$1"; shift
done
case "$img" in
  *clean*) exit 0 ;;
  *vuln*) echo '{}' >"$out"; exit 1 ;;
  *broken*) exit 1 ;;
esac
exit 3
FAKE
  chmod +x "$tmp/bin/trivy"
  expect() { # expect <描述> <期望結束碼> <清單內容...>
    desc="$1"; want="$2"; shift 2
    printf '%s\n' "$@" >"$tmp/list"
    got=0
    PATH="$tmp/bin:$PATH" scan "$tmp/list" "$tmp/out" >/dev/null 2>&1 || got=$?
    [ "$got" -eq "$want" ] || { echo "selftest FAIL：$desc（期望 $want，實際 $got）" >&2; exit 1; }
  }
  expect "全部乾淨" 0 a/clean:1 b/clean:2
  expect "有可修復漏洞" 1 a/clean:1 b/vuln:1
  expect "有映像掃不起來" 2 a/clean:1 b/broken:1
  expect "掃不起來優先於漏洞" 2 a/vuln:1 b/broken:1
  expect "空行略過" 0 a/clean:1 ""
  echo "[scan-deployed-images] selftest OK"
  exit 0
fi

list="${1:?usage: scan-deployed-images.sh <image-list> | --selftest}"
scan "$list" "$CI_PROJECT_DIR/trivy-deployed-images"
