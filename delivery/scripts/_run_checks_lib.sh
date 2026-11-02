#!/usr/bin/env bash
# _run_checks_lib.sh — 「一串互不依賴的檢查，全部跑完再一次報告」的共用函式（被 source）。
#
# 為什麼不讓 job 的 script: 逐行跑：GitLab 的 script 第一個失敗就中止，後面的檢查要等人修完、
# 重推、再等一輪 pipeline 才看得到。一次 MR 同時踩到三條守門時，要紅燈三輪。這裡每個檢查失敗只記下
# 來，最後彙總，一輪就看到全部。
#
# 用法：
#   source "$(dirname "${BASH_SOURCE[0]}")/_run_checks_lib.sh"
#   run_check "標題" 指令 參數...
#   ...
#   run_checks_finish        # 彙總；有任何失敗就以非零結束
#
# 忘了呼叫 run_checks_finish 不會讓失敗變綠燈：source 時會註冊 EXIT trap，有失敗卻沒彙總就以非零結束。
# 這道防線存在的理由是「失敗被吃掉」比「失敗太晚才看到」嚴重得多。
#
# 輸出：成功的檢查只印一行；失敗的才印完整輸出（避免 pyright／ruff 的長輸出淹沒 log）。
# 自測：bash infra/delivery/scripts/_run_checks_lib.sh --selftest（由 run-guard-selftests.sh 自動發現）。
#
# 本檔是 scripts/ci/_run_checks_lib.sh 的副本（除了這段自測路徑與下面的同步說明，內容逐行一致）：
# 部署側 runner 不得 source 應用側目錄，否則 infra/ 拆倉時會帶不走。同步由 app runner 的
# 「Run-Checks Lib Copies In Sync」檢查把關；infra/ 拆成獨立倉後，那條檢查隨應用側一起移除。

RUN_CHECKS_COUNT=0
RUN_CHECKS_FAIL=0
RUN_CHECKS_FAILED=()
RUN_CHECKS_START=$(date +%s)
_RUN_CHECKS_FINISHED=0

run_check() {
  local title="$1"
  shift
  RUN_CHECKS_COUNT=$((RUN_CHECKS_COUNT + 1))
  local started log rc
  started=$(date +%s)
  log="$(mktemp)"
  echo -n "  ▶ [$title] ... "
  if "$@" >"$log" 2>&1; then
    echo "✅ PASS ($(($(date +%s) - started))s)"
  else
    rc=$?
    echo "❌ FAILED (exit $rc)"
    echo "────────────────────────────────────────────────────────────────"
    cat "$log"
    echo "────────────────────────────────────────────────────────────────"
    RUN_CHECKS_FAIL=$((RUN_CHECKS_FAIL + 1))
    RUN_CHECKS_FAILED+=("$title")
  fi
  rm -f "$log"
}

run_checks_finish() {
  _RUN_CHECKS_FINISHED=1
  local total=$(($(date +%s) - RUN_CHECKS_START))
  echo "================================================================"
  if [ "$RUN_CHECKS_FAIL" -eq 0 ]; then
    echo " 🎉 全部 ${RUN_CHECKS_COUNT} 項檢查通過（${total}s）"
    echo "================================================================"
    return 0
  fi
  echo " 🚨 ${RUN_CHECKS_FAIL} / ${RUN_CHECKS_COUNT} 項檢查失敗（${total}s）："
  printf '    ✗ %s\n' "${RUN_CHECKS_FAILED[@]}"
  echo "================================================================"
  exit 1
}

_run_checks_exit_guard() {
  if [ "$RUN_CHECKS_FAIL" -gt 0 ] && [ "$_RUN_CHECKS_FINISHED" -eq 0 ]; then
    echo "ERROR: ${RUN_CHECKS_FAIL} 項檢查失敗，但腳本沒有呼叫 run_checks_finish；以非零結束。" >&2
    exit 1
  fi
}
trap _run_checks_exit_guard EXIT

_run_checks_selftest() {
  local lib marker rc=0 out
  lib="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_run_checks_lib.sh"
  marker="$(mktemp -u)"

  expect() { # expect <描述> <期望 exit code> <實際 exit code>
    if [ "$2" -ne "$3" ]; then
      echo "selftest FAIL: $1（期望 exit $2，實際 $3）" >&2
      rc=1
    fi
  }

  bash -c 'source "$1"; run_check ok1 true; run_check ok2 true; run_checks_finish' _ "$lib" >/dev/null 2>&1
  expect "全部通過應為 0" 0 $?

  bash -c 'source "$1"; run_check bad false; run_check after touch "$2"; run_checks_finish' _ "$lib" "$marker" >/dev/null 2>&1
  expect "有失敗應為 1" 1 $?
  if [ ! -e "$marker" ]; then
    echo "selftest FAIL: 失敗之後的檢查沒有被執行（應該跑完全部）" >&2
    rc=1
  fi
  rm -f "$marker"

  bash -c 'source "$1"; run_check bad false' _ "$lib" >/dev/null 2>&1
  expect "失敗但忘了 run_checks_finish 也應為 1（EXIT trap）" 1 $?

  bash -c 'source "$1"; run_check missing /nonexistent/cmd-xyz; run_checks_finish' _ "$lib" >/dev/null 2>&1
  expect "找不到的指令算失敗" 1 $?

  out=$(bash -c 'source "$1"; run_check bad-one false; run_check bad-two false; run_checks_finish' _ "$lib" 2>&1 || true)
  case "$out" in
    *"bad-one"*"bad-two"*) ;;
    *)
      echo "selftest FAIL: 彙總沒有列出全部失敗的檢查標題" >&2
      rc=1
      ;;
  esac

  [ "$rc" -eq 0 ] && echo "[_run_checks_lib] selftest OK"
  return "$rc"
}

# 直接執行（不是被 source）時只接受 --selftest。
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  trap - EXIT
  if [ "${1:-}" = "--selftest" ]; then
    _run_checks_selftest
    exit $?
  fi
  echo "用法：source 本檔使用；或 bash $0 --selftest" >&2
  exit 2
fi
