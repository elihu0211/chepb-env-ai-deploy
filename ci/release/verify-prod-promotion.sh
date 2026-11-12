#!/usr/bin/env bash
set -euo pipefail

# promote-prod 的 smoke test 閘（docs/promote-prod.md「晉升後 smoke test 與自動回退」）。
# 用法：verify-prod-promotion.sh baseline|verify <promote 目錄>
#   baseline  建 tag 之前跑：prod 還是舊版，記下每一項檢查的現況。永遠 exit 0（失敗只是基準，不擋晉升）。
#   verify    建 tag 與 Release 之後跑：等新版接手，再驗；有「退步」就自動回退到晉升前正在上線的那一版。
# 退步＝同一項檢查晉升前通過、晉升後失敗。晉升前就失敗的（LLM 上游被封鎖、沒設登入帳號……）回退修不好，不回退。
# 檢查與判定在 smoke_prod.py。公網的 /api/v1/health 被閘道擋成 404，版本訊號走登入後 /api/v1/auth/me 的
# X-Build-Commit：基準（晉升前的映像）讀得到、且等於它自己的映像 revision，晉升後才「嚴格」——等到標頭變成
# 新 backend 映像的 commit 才算新版接手，窗口內等不到就當退步（滾動更新卡住）。基準讀不到標頭（映像還不支援）
# 或讀不到映像 revision，退回固定等待 SMOKE_SETTLE_SECONDS，版本不驗證。backend 映像沒換時也用固定等待。
#
# exit：0 全過；1 退步（已自動回退，或 SMOKE_AUTO_ROLLBACK=false 而未回退）；2 自動回退本身失敗、或 smoke 沒產出結果，
#       都要人立刻處理；3 只有晉升前就有的失敗（沒回退，prod 是新版但這些項目沒被驗證到）。
# 由 publish-prod-promotion.sh 從它複製的工具目錄呼叫（之後的 checkout 會換掉工作樹裡的腳本）；
# 需要環境變數 PROMOTE_LIVE（晉升前的 tag）、verify 還要 PROMOTE_TAG（這次建的 tag）。

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# --selftest：用假的 smoke_prod.py（run 只複製預先寫好的結果並記下參數、revision 查表、其餘走真的實作）與假的
# rollback-prod.sh 跑完各分支，釘住 exit code、「回退了幾次、回到哪個 tag」與「有沒有要求新版」。
# 不碰網路、不真的 sleep（等待秒數全設 0）。
if [ "${1:-}" = "--selftest" ]; then
  T="$(mktemp -d)"
  trap 'rm -rf "$T"' EXIT
  LIVE=prod/v9.9.8; NEW=prod/v9.9.9
  LIVE_REV="1111111111111111111111111111111111111111"; NEW_REV="2222222222222222222222222222222222222222"
  cp "${BASH_SOURCE[0]}" "$T/verify-prod-promotion.sh"
  cat > "$T/smoke_prod.py" <<PY
import os, runpy, shutil, sys
args = sys.argv[1:]
if args[0] == "run":
    out = args[args.index("--out") + 1]
    key = "FIX_BASE" if "baseline" in out else "FIX_RB" if "after-rollback" in out else "FIX_AFTER"
    with open("$T/runs", "a") as f:
        f.write(" ".join(args) + "\n")
    if os.environ.get(key):
        shutil.copy(os.environ[key], out)
    sys.exit(0)
if args[0] == "revision":
    ref = args[args.index("--git-ref") + 1]
    revs = dict(kv.split("=") for kv in os.environ.get("STUB_REVS", "").split())
    if ref not in revs:
        sys.exit(1)
    print(revs[ref])
    sys.exit(0)
runpy.run_path("$HERE/smoke_prod.py", run_name="__main__")
PY
  printf '#!/usr/bin/env bash\necho "rolled $*" >> "%s/rollbacks"\nexit "${STUB_ROLLBACK_RC:-0}"\n' "$T" > "$T/rollback-prod.sh"
  fixture() { # <檔名> <嚴格 0|1> [失敗的檢查...]
    local f="$T/$1.json" strict="$2"; shift 2
    python3 - "$f" "$strict" "$@" <<'PY'
import json, sys
bad = set(sys.argv[3:])
checks = ("frontend", "login", "version", "retrieval", "qa")
res = {c: {"ok": c not in bad, "detail": "d"} for c in checks}
res["version"]["strict"] = sys.argv[2] == "1"
json.dump({"checks": res}, open(sys.argv[1], "w"))
PY
  }
  fixture ok 0; fixture qa_bad 0 qa; fixture login_qa_bad 0 login qa
  fixture sok 1; fixture s_ver_bad 1 version
  fail() { echo "selftest 失敗：$*" >&2; cat "$T/log" >&2; exit 1; }
  scenario() { # <名稱> <預期 exit> <預期回退次數> <baseline> <after> <回退後> [VAR=值...]
    local name="$1" want_rc="$2" want_rb="$3" base="$4" after="$5" rb="$6"; shift 6
    local out; out="$(mktemp -d -p "$T")"; rm -f "$T/rollbacks" "$T/runs"
    local rc=0
    ( export SMOKE_SETTLE_SECONDS=0 SMOKE_WINDOW_SECONDS=0 SMOKE_INTERVAL_SECONDS=1 SMOKE_ROLLBACK_SETTLE_SECONDS=0 \
        SMOKE_STRICT_SETTLE_SECONDS=0 SMOKE_STRICT_WINDOW_SECONDS=0 \
        FIX_BASE="${base:+$T/$base.json}" FIX_AFTER="${after:+$T/$after.json}" FIX_RB="${rb:+$T/$rb.json}" \
        PROMOTE_LIVE=$LIVE PROMOTE_TAG=$NEW STUB_REVS="$LIVE=$LIVE_REV $NEW=$NEW_REV" "$@"
      bash "$T/verify-prod-promotion.sh" baseline "$out" && bash "$T/verify-prod-promotion.sh" verify "$out" ) >"$T/log" 2>&1 || rc=$?
    local got_rb=0; [ -f "$T/rollbacks" ] && got_rb="$(wc -l < "$T/rollbacks" | tr -d ' ')"
    if [ "$rc" != "$want_rc" ] || [ "$got_rb" != "$want_rb" ]; then
      fail "$name（exit $rc，預期 $want_rc；回退 $got_rb 次，預期 $want_rb）"
    fi
    # 自動回退一律回到晉升前正在上線的 tag，不用 rollback-prod.sh 預設的「上一次晉升」
    if [ "$want_rb" != 0 ] && [ "$(head -1 "$T/rollbacks")" != "rolled $LIVE" ]; then fail "$name：回退沒有指名 $LIVE（$(head -1 "$T/rollbacks")）"; fi
  }
  ran() { grep -q -- "$1" "$T/runs" || fail "$2（沒有符合 '$1' 的 smoke run）"; }
  ran_not() { ! grep -q -- "$1" "$T/runs" || fail "$2（不該有符合 '$1' 的 smoke run）"; }
  scenario "全過不回退"             0 0 ok      ok      ""
  scenario "退步→自動回退"          1 1 ok      qa_bad  ok
  scenario "回退後仍失敗仍 exit 1"  1 1 ok      qa_bad  qa_bad
  scenario "既有故障不回退"         3 0 qa_bad  qa_bad  ""
  scenario "既有加退步仍回退"       1 1 qa_bad  login_qa_bad ok
  scenario "關掉自動回退"           1 0 ok      qa_bad  "" SMOKE_AUTO_ROLLBACK=false
  scenario "回退本身失敗"           2 1 ok      qa_bad  "" STUB_ROLLBACK_RC=1
  scenario "沒有基準視為既有故障"   3 0 ""      qa_bad  ""
  scenario "smoke 沒產出結果"       2 0 ok      ""      ""
  # 版本：基準嚴格通過 → 基準與晉升後都要求對應映像的 commit；回退後要求回到舊版
  scenario "嚴格：新版接手且全過"   0 0 sok     sok     ""
  ran "smoke-baseline.json.*--expect-commit $LIVE_REV" "基準要驗舊版"; ran "smoke-after.json.*--expect-commit $NEW_REV" "晉升後要驗新版"
  scenario "嚴格：新版沒接手→回退"  1 1 sok     s_ver_bad sok
  ran "smoke-after-rollback.json.*--expect-commit $LIVE_REV" "回退後要驗回舊版"
  # 基準沒有版本標頭（映像還不支援）→ 不要求新版，固定等待
  scenario "基準不支援版本→不驗版本" 0 0 ok     ok      ""
  ran_not "smoke-after.json.*--expect-commit" "基準不嚴格就不能要求新版"
  # 讀不到映像 revision → 同樣退回固定等待
  scenario "讀不到映像 revision"    0 0 sok     sok     "" STUB_REVS=
  ran_not "smoke-after.json.*--expect-commit" "沒有預期 commit 就不能要求新版"
  echo "[verify-prod-promotion] selftest OK"
  exit 0
fi

MODE="${1:?Usage: $0 baseline|verify <promote-dir>}"
OUT="${2:?promote-dir}"
SMOKE=(python3 "$HERE/smoke_prod.py")
BASELINE="$OUT/smoke-baseline.json"
LIVE="${PROMOTE_LIVE:-}"

# 某個 tag 的 prod overlay 所引用 backend 映像的完整 revision；讀不到就是空字串（呼叫端退回固定等待）。
revision_of() { [ -z "$1" ] || "${SMOKE[@]}" revision --git-ref "$1" 2>/dev/null || true; }

case "$MODE" in
  baseline)
    LIVE_REV="$(revision_of "$LIVE")"
    EXP=(); [ -z "$LIVE_REV" ] || EXP=(--expect-commit "$LIVE_REV")
    echo "== smoke test：晉升前基準（prod 仍是 ${LIVE:-目前版本}${LIVE_REV:+，backend 映像 ${LIVE_REV:0:8}}）=="
    "${SMOKE[@]}" run --out "$BASELINE" --attempts 2 --interval 30 ${EXP[@]+"${EXP[@]}"} \
      || echo "晉升前就有失敗的項目：這些項目晉升後即使失敗也不會自動回退（回退修不好既有故障）。"
    exit 0
    ;;
  verify) ;;
  *) echo "Usage: $0 baseline|verify <promote-dir>" >&2; exit 2 ;;
esac

TAG="${PROMOTE_TAG:-（未知）}"
SETTLE="${SMOKE_SETTLE_SECONDS:-420}"
WINDOW="${SMOKE_WINDOW_SECONDS:-900}"
INTERVAL="${SMOKE_INTERVAL_SECONDS:-60}"

if [ ! -s "$BASELINE" ]; then
  echo "警告：沒有晉升前基準（$BASELINE），所有失敗都視為既有故障，不會自動回退。" >&2
  echo '{"checks": {}}' > "$BASELINE"
fi

LIVE_REV="$(revision_of "$LIVE")"
NEW_REV="$(revision_of "$TAG")"
EXP=()
if [ -n "$NEW_REV" ] && "${SMOKE[@]}" supports-version --baseline "$BASELINE"; then
  EXP=(--expect-commit "$NEW_REV")
  if [ "$NEW_REV" != "$LIVE_REV" ]; then
    SETTLE="${SMOKE_STRICT_SETTLE_SECONDS:-120}"
    WINDOW="${SMOKE_STRICT_WINDOW_SECONDS:-1500}"
    echo "版本驗證：backend 映像 ${LIVE_REV:0:8} → ${NEW_REV:0:8}，等 /auth/me 的 X-Build-Commit 變成新版才算接手。"
  else
    echo "版本驗證：backend 映像沒換（${NEW_REV:0:8}），其餘元件沒有版本訊號，沿用固定等待。"
  fi
else
  echo "版本不驗證：晉升前的映像沒有 X-Build-Commit，或讀不到映像 revision；改為固定等待。"
fi

echo "== smoke test：晉升後（${TAG}）：先等 ${SETTLE}s 讓 Argo CD 同步與滾動更新，之後 ${WINDOW}s 內每 ${INTERVAL}s 重試到全過 =="
sleep "$SETTLE"
"${SMOKE[@]}" run --out "$OUT/smoke-after.json" --attempts $((WINDOW / INTERVAL + 1)) --interval "$INTERVAL" ${EXP[@]+"${EXP[@]}"} || true
[ -s "$OUT/smoke-after.json" ] || { echo "ERROR: smoke test 沒有產出結果（${TAG} 未驗證，也沒回退），請人工確認 prod。" >&2; exit 2; }
rc=0
echo "== 判定（與晉升前基準比較）=="
"${SMOKE[@]}" verdict --baseline "$BASELINE" --after "$OUT/smoke-after.json" || rc=$?
case "$rc" in
  0) echo "smoke test 通過：${TAG}。"; exit 0 ;;
  11) echo "沒有退步，但有晉升前就失敗的項目（見上），這些項目沒被驗證到：${TAG} 保留，不回退。"; exit 3 ;;
  10) ;;
  *) exit "$rc" ;;
esac

if [ "${SMOKE_AUTO_ROLLBACK:-true}" != true ]; then
  echo "SMOKE_AUTO_ROLLBACK=false：不自動回退。要回退請在 main pipeline 按 rollback-prod。" >&2
  exit 1
fi
echo "== ${TAG} 退步，自動回退到晉升前正在上線的 ${LIVE:?}（rollback-prod）=="
# 明確指名 ${LIVE}：rollback-prod 預設回到「上一次晉升」，手動回退過再晉升時那可能是當初被退掉的壞版本。
if ! bash "$HERE/rollback-prod.sh" "$LIVE"; then
  echo "ERROR: 自動回退失敗，${TAG} 仍在 prod。立刻按 rollback-prod，或在要回去的 commit 上手動建更高版號的 tag（docs/promote-prod.md）。" >&2
  exit 2
fi
ROLLBACK_SETTLE="${SMOKE_ROLLBACK_SETTLE_SECONDS:-420}"
echo "== 回退後複驗：等 ${ROLLBACK_SETTLE}s 讓 Argo CD 改追回退 tag =="
sleep "$ROLLBACK_SETTLE"
BACK=()
[ ${#EXP[@]} -eq 0 ] || [ -z "$LIVE_REV" ] || BACK=(--expect-commit "$LIVE_REV")
"${SMOKE[@]}" run --out "$OUT/smoke-after-rollback.json" --attempts 5 --interval "$INTERVAL" ${BACK[@]+"${BACK[@]}"} || true
if [ -s "$OUT/smoke-after-rollback.json" ]; then
  "${SMOKE[@]}" verdict --baseline "$BASELINE" --after "$OUT/smoke-after-rollback.json" \
    || echo "回退後仍有失敗的項目：問題不只在這次發版的內容，請人工查（回退本身已完成）。"
fi
echo "已自動回退 ${TAG}；smoke 結果在 artifacts 的 smoke-*.json。"
exit 1
