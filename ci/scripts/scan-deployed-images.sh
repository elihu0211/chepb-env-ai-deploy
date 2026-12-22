#!/bin/sh
# 逐張掃 $1 清單內的映像（CRITICAL/HIGH、略過尚無修復版本者），報告寫到 trivy-deployed-images/。
#
# 結束碼：0 全部乾淨；1 只有可修復的 HIGH；3 有可修復的 CRITICAL；2 有映像掃不起來（拉取失敗等，視為
# 掃描本身壞掉，優先於 3）。
# 循序執行：trivy 的 cache 一次只允許一個 process 存取。
# 豁免：只收「查證為不受影響」的 ci/security/deployed-images.openvex.json（OpenVEX，格式由
# check-upstream-advisories.py 的自測把關）。真受影響的靠升版，本庫不用 .trivyignore。
#
# 自測：sh ci/scripts/scan-deployed-images.sh --selftest（以假的 trivy 驗結束碼對應）
set -eu

scan() { # scan <清單> <輸出目錄>
  list="$1"
  outdir="$2"
  mkdir -p "$outdir"
  vex="$(dirname "$0")/../security/deployed-images.openvex.json"
  high=0
  critical=0
  broken=0
  while IFS= read -r img; do
    [ -n "$img" ] || continue
    report="$outdir/$(echo "$img" | tr '/:@' '___').json"
    echo "=== $img ==="
    rc=0
    trivy image --timeout 10m --scanners vuln --severity CRITICAL,HIGH --ignore-unfixed \
      --vex "$vex" --exit-code 1 --format json --output "$report" "$img" || rc=$?
    if [ "$rc" -eq 0 ]; then
      echo "OK"
      continue
    fi
    if [ "$rc" -eq 1 ] && [ -s "$report" ]; then
      # 報告已寫出：把命中的 CVE 摘要印進 job log，免得要下載 artifact 才看得到。
      trivy convert --format table --severity CRITICAL,HIGH "$report" || true
      # 再以同一套參數只問 CRITICAL（映像層已快取），不解析報告內容。
      crit_report="${report%.json}.critical.json"
      rc=0
      trivy image --timeout 10m --scanners vuln --severity CRITICAL --ignore-unfixed \
        --vex "$vex" --exit-code 1 --format json --output "$crit_report" "$img" || rc=$?
      if [ "$rc" -eq 0 ]; then
        high=1
      elif [ "$rc" -eq 1 ] && [ -s "$crit_report" ]; then
        echo "CRITICAL：$img"
        critical=1
      else
        echo "掃描失敗（exit ${rc}）：$img"
        broken=1
      fi
    else
      echo "掃描失敗（exit ${rc}）：$img"
      broken=1
    fi
  done <"$list"
  # 掃不起來比掃出問題更該處理，所以 2 優先。
  [ "$broken" -eq 0 ] || return 2
  [ "$critical" -eq 0 ] || return 3
  return "$high"
}

if [ "${1:-}" = "--selftest" ]; then
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  mkdir "$tmp/bin"
  # 假 trivy：映像名含 clean→0；含 high→只在問到 HIGH 時寫報告、exit 1；含 critical→一律寫報告、exit 1；
  # 含 broken→exit 1 但不寫報告（拉取失敗）；convert 一律成功。沒帶 --vex 就 exit 3。
  cat >"$tmp/bin/trivy" <<'FAKE'
#!/bin/sh
[ "$1" = "convert" ] && exit 0
out=""; img=""; sev=""; vex=""
while [ $# -gt 0 ]; do
  case "$1" in
    --output) out="$2"; shift ;;
    --severity) sev="$2"; shift ;;
    --vex) vex="$2"; shift ;;
  esac
  img="$1"; shift
done
[ -n "$vex" ] || exit 3
case "$img" in
  *clean*) exit 0 ;;
  *critical*) echo '{}' >"$out"; exit 1 ;;
  *high*) case "$sev" in *HIGH*) echo '{}' >"$out"; exit 1 ;; *) exit 0 ;; esac ;;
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
  expect "只有 HIGH" 1 a/clean:1 b/high:1
  expect "有 CRITICAL" 3 a/high:1 b/critical:1 c/clean:1
  expect "有映像掃不起來" 2 a/clean:1 b/broken:1
  expect "掃不起來優先於漏洞" 2 a/critical:1 b/broken:1
  expect "空行略過" 0 a/clean:1 ""
  echo "[scan-deployed-images] selftest OK"
  exit 0
fi

list="${1:?usage: scan-deployed-images.sh <image-list> | --selftest}"
scan "$list" trivy-deployed-images
