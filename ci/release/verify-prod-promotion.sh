#!/usr/bin/env bash
set -euo pipefail

# promote-prod 的 smoke test 閘（docs/promote-prod.md「晉升後 smoke test 與自動回退」）。
# 用法：verify-prod-promotion.sh baseline|verify <promote 目錄>
#   baseline  建 tag 之前跑：prod 還是舊版，記下每一項檢查的現況。永遠 exit 0（失敗只是基準，不擋晉升）。
#   verify    建 tag 與 Release 之後跑：等到新版換好才驗；有「退步」就自動回退到晉升前正在上線的那一版。
# 退步＝同一項檢查晉升前通過、晉升後失敗。晉升前就失敗的（LLM 上游被封鎖……）回退修不好，不回退。
# 檢查與判定在 smoke_prod.py。「新版換好了」由叢集自己公布：Argo CD 同步完、確認後端、前端與 Keycloak 都換版之後，
# 閘道才對 /-/release/<版本> 回 204（apps/overlays/prod/gateway/httproute-release.yaml，D41）。固定等待不可靠：
# 換版前要先把映像拉進節點，實測要 4 到 24 分鐘，慢的時候更久，太早驗測到的是舊版。
# SMOKE_ROLLOUT_SECONDS 內等不到仍跑檢查（換到一半壞掉要能回退），但全過也只代表舊版正常，不算通過。
#
# exit：0 全過；1 退步（已自動回退，或 SMOKE_AUTO_ROLLBACK=false 而未回退）；2 自動回退本身失敗、或 smoke 沒產出結果，
#       都要人立刻處理；3 只有晉升前就有的失敗（沒回退，prod 是新版但這些項目沒被驗證到）；4 退步，但回退會跨過
#       舊版接不上的 migration（migration_gate.py，D40）而沒有回退，prod 仍是退步的新版，要人立刻處理；
#       5 沒有退步，但等不到新版換好、或網域解析不到，未驗證到新版（沒回退）。
# baseline 由 publish-prod-promotion.sh 從它複製的工具目錄呼叫（之後的 checkout 會換掉工作樹裡的腳本），verify 由
# promote-prod.yml 的下一個 step 直接呼叫；需要環境變數 PROMOTE_LIVE（晉升前的 tag）、verify 還要 PROMOTE_TAG（這次建的 tag）。

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# --selftest：用假的 smoke_prod.py（run 只複製預先寫好的結果並記下參數；wait-release 只看問的版本在不在
# STUB_SERVING 裡；其餘走真的實作）與假的 rollback-prod.sh 跑完各分支，釘住 exit code 與「回退了幾次、回到哪個 tag」。
# 不碰網路、不真的 sleep（等待秒數全設 0）。
if [ "${1:-}" = "--selftest" ]; then
  T="$(mktemp -d)"
  trap 'rm -rf "$T"' EXIT
  LIVE=prod/v9.9.8; NEW=prod/v9.9.9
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
if args[0] == "wait-release":
    version = args[args.index("--release") + 1]
    with open("$T/waits", "a") as f:
        f.write(version + "\n")
    sys.exit(0 if version in os.environ["STUB_SERVING"].split() else 12)
runpy.run_path("$HERE/smoke_prod.py", run_name="__main__")
PY
  printf '#!/usr/bin/env bash\necho "rolled $*" >> "%s/rollbacks"\nexit "${STUB_ROLLBACK_RC:-0}"\n' "$T" > "$T/rollback-prod.sh"
  # 晉升前的 tag 是一次回退：tag 名是 v9.9.8，內容（版本標籤）是 v9.9.5。回退後要等的是內容的版本。
  LIVE_CONTENT=v9.9.5
  git init -q "$T/repo"
  mkdir -p "$T/repo/apps/overlays/prod/version"
  printf 'labels:\n- pairs:\n    app.kubernetes.io/version: %s\n' "$LIVE_CONTENT" > "$T/repo/apps/overlays/prod/version/kustomization.yaml"
  git -C "$T/repo" add -A
  git -C "$T/repo" -c user.name=t -c user.email=t@t commit -q -m t
  git -C "$T/repo" -c user.name=t -c user.email=t@t tag -a "$LIVE" -m t
  fixture() { # <檔名> [失敗的檢查...]
    local f="$T/$1.json"; shift
    python3 - "$f" "$@" <<'PY'
import json, sys
bad = set(sys.argv[2:])
checks = ("frontend", "qa")
dns = {a.removesuffix(":dns") for a in bad if a.endswith(":dns")}
json.dump({"checks": {c: {"ok": c not in bad | dns, "detail": "d", "unresolved": c in dns} for c in checks}}, open(sys.argv[1], "w"))
PY
  }
  fixture ok; fixture qa_bad qa; fixture front_qa_bad frontend qa; fixture dns_lost frontend:dns qa:dns
  fail() { echo "selftest 失敗：$*" >&2; cat "$T/log" >&2; exit 1; }
  scenario() { # <名稱> <預期 exit> <預期回退次數> <baseline> <after> <回退後> [VAR=值...]
    local name="$1" want_rc="$2" want_rb="$3" base="$4" after="$5" rb="$6"; shift 6
    local out; out="$(mktemp -d -p "$T")"; rm -f "$T/rollbacks" "$T/runs"; : > "$T/waits"
    local rc=0
    ( cd "$T/repo"
      export SMOKE_WINDOW_SECONDS=0 SMOKE_INTERVAL_SECONDS=1 STUB_SERVING="${NEW#prod/} $LIVE_CONTENT" \
        FIX_BASE="${base:+$T/$base.json}" FIX_AFTER="${after:+$T/$after.json}" FIX_RB="${rb:+$T/$rb.json}" \
        PROMOTE_LIVE=$LIVE PROMOTE_TAG=$NEW "$@"
      bash "$T/verify-prod-promotion.sh" baseline "$out" && bash "$T/verify-prod-promotion.sh" verify "$out" ) >"$T/log" 2>&1 || rc=$?
    local got_rb=0; [ -f "$T/rollbacks" ] && got_rb="$(wc -l < "$T/rollbacks" | tr -d ' ')"
    if [ "$rc" != "$want_rc" ] || [ "$got_rb" != "$want_rb" ]; then
      fail "$name（exit $rc，預期 $want_rc；回退 $got_rb 次，預期 $want_rb）"
    fi
    # 每次都要先問這次晉升的版本換好了沒；回退成功後複驗的是被回到的內容，不是新版。
    local want_waits="${NEW#prod/}" got_waits
    if [ "$want_rb" != 0 ] && [ "$want_rc" = 1 ]; then want_waits="$want_waits $LIVE_CONTENT"; fi
    got_waits="$(tr '\n' ' ' < "$T/waits")"
    if [ "${got_waits% }" != "$want_waits" ]; then fail "$name：等待換版的版本是「${got_waits% }」，預期「$want_waits」"; fi
    # 自動回退一律回到晉升前正在上線的 tag，不用 rollback-prod.sh 預設的「上一次晉升」
    if [ "$want_rb" != 0 ] && [ "$(head -1 "$T/rollbacks")" != "rolled $LIVE" ]; then fail "$name：回退沒有指名 $LIVE（$(head -1 "$T/rollbacks")）"; fi
  }
  scenario "全過不回退"             0 0 ok      ok      ""
  scenario "退步→自動回退"          1 1 ok      qa_bad  ok
  scenario "回退後仍失敗仍 exit 1"  1 1 ok      qa_bad  qa_bad
  scenario "既有故障不回退"         3 0 qa_bad  qa_bad  ""
  scenario "既有加退步仍回退"       1 1 qa_bad  front_qa_bad ok
  scenario "關掉自動回退"           1 0 ok      qa_bad  "" SMOKE_AUTO_ROLLBACK=false
  scenario "回退本身失敗"           2 1 ok      qa_bad  "" STUB_ROLLBACK_RC=1
  scenario "回退被 migration 擋下"  4 1 ok      qa_bad  "" STUB_ROLLBACK_RC=4
  scenario "沒有基準視為既有故障"   3 0 ""      qa_bad  ""
  scenario "smoke 沒產出結果"       2 0 ok      ""      ""
  # 還是舊版時檢查會全過（測到的是舊版）：不得判定通過。2026-12-24 的 prod/v0.144.0 就是這樣。
  scenario "還是舊版，不算通過"     5 0 ok      ok      "" STUB_SERVING=
  scenario "還是舊版，既有故障"     5 0 qa_bad  qa_bad  "" STUB_SERVING=
  # 換版換到一半就壞了，也等不到換版完成：有退步仍要回退。
  scenario "沒換完就退步仍回退"     1 1 ok      qa_bad  ok STUB_SERVING=
  # 網域解析不到：沒打到 prod，未驗證、不回退
  scenario "解析不到不回退"         5 0 ok      dns_lost ""
  echo "[verify-prod-promotion] selftest OK"
  exit 0
fi

MODE="${1:?Usage: $0 baseline|verify <promote-dir>}"
OUT="${2:?promote-dir}"
SMOKE=(python3 "$HERE/smoke_prod.py")
BASELINE="$OUT/smoke-baseline.json"
LIVE="${PROMOTE_LIVE:-}"

case "$MODE" in
  baseline)
    echo "== smoke test：晉升前基準（prod 仍是 ${LIVE:-目前版本}）=="
    "${SMOKE[@]}" run --out "$BASELINE" --attempts 2 --interval 30 \
      || echo "晉升前就有失敗的項目：這些項目晉升後即使失敗也不會自動回退（回退修不好既有故障）。"
    exit 0
    ;;
  verify) ;;
  *) echo "Usage: $0 baseline|verify <promote-dir>" >&2; exit 2 ;;
esac

TAG="${PROMOTE_TAG:-（未知）}"
ROLLOUT="${SMOKE_ROLLOUT_SECONDS:-3600}"
WINDOW="${SMOKE_WINDOW_SECONDS:-900}"
INTERVAL="${SMOKE_INTERVAL_SECONDS:-60}"

if [ ! -s "$BASELINE" ]; then
  echo "警告：沒有晉升前基準（$BASELINE），所有失敗都視為既有故障，不會自動回退。" >&2
  echo '{"checks": {}}' > "$BASELINE"
fi

echo "== smoke test：晉升後（${TAG}）：先等新版換好（最多 ${ROLLOUT}s），之後 ${WINDOW}s 內每 ${INTERVAL}s 重試到全過 =="
CONFIRMED=true
"${SMOKE[@]}" wait-release --release "${TAG#prod/}" --timeout "$ROLLOUT" --interval 30 || CONFIRMED=false
[ "$CONFIRMED" = true ] || echo "等不到 ${TAG} 換好：以下檢查測到的可能還是舊版，只用來判斷有沒有退步。"
"${SMOKE[@]}" run --out "$OUT/smoke-after.json" --attempts $((WINDOW / INTERVAL + 1)) --interval "$INTERVAL" || true
[ -s "$OUT/smoke-after.json" ] || { echo "ERROR: smoke test 沒有產出結果（${TAG} 未驗證，也沒回退），請人工確認 prod。" >&2; exit 2; }
rc=0
echo "== 判定（與晉升前基準比較）=="
"${SMOKE[@]}" verdict --baseline "$BASELINE" --after "$OUT/smoke-after.json" || rc=$?
if [ "$CONFIRMED" != true ] && { [ "$rc" = 0 ] || [ "$rc" = 11 ]; }; then
  echo "::error title=未驗證到新版::${ROLLOUT}s 內沒有等到 ${TAG} 換好，smoke test 測到的可能是舊版。沒有退步，所以沒有回退；下一步見 docs/promote-prod.md「未驗證到新版」。"
  exit 5
fi
case "$rc" in
  0) echo "smoke test 通過：${TAG}。"; exit 0 ;;
  13)
    echo "::error title=網域解析不到::smoke test 打不到 prod（DNS），${TAG} 未驗證，沒有回退。修好 DNS 後照 docs/promote-prod.md「未驗證到新版」手動驗證。"
    exit 5
    ;;
  11) echo "沒有退步，但有晉升前就失敗的項目（見上），這些項目沒被驗證到：${TAG} 保留，不回退。"; exit 3 ;;
  10) ;;
  *) exit "$rc" ;;
esac

if [ "${SMOKE_AUTO_ROLLBACK:-true}" != true ]; then
  echo "SMOKE_AUTO_ROLLBACK=false：不自動回退。要回退請手動執行 rollback-prod workflow。" >&2
  exit 1
fi
echo "== ${TAG} 退步，自動回退到晉升前正在上線的 ${LIVE:?}（rollback-prod）=="
# 明確指名 ${LIVE}：rollback-prod 預設回到「上一次晉升」，手動回退過再晉升時那可能是當初被退掉的壞版本。
rb=0
bash "$HERE/rollback-prod.sh" "$LIVE" || rb=$?
case "$rb" in
  0) ;;
  4)
    echo "ERROR: 回退被 migration 擋下（原因與下一步見上），${TAG} 仍在 prod 且有退步，立刻處理。" >&2
    exit 4
    ;;
  *)
    echo "ERROR: 自動回退失敗，${TAG} 仍在 prod。立刻執行 rollback-prod workflow，或在要回去的 commit 上手動建更高版號的 tag（docs/promote-prod.md）。" >&2
    exit 2
    ;;
esac
# 閘道公布的是內容的版本標籤；晉升前的 tag 若本身是回退，標籤不等於 tag 名，所以從那個 commit 讀。
BACK="$(git show "${LIVE}^{commit}:apps/overlays/prod/version/kustomization.yaml" | sed -n 's|^ *app.kubernetes.io/version: ||p' || true)"
ROLLBACK_WAIT="${SMOKE_ROLLBACK_SECONDS:-1200}"
echo "== 回退後複驗：等 ${BACK} 換回來（最多 ${ROLLBACK_WAIT}s）=="
"${SMOKE[@]}" wait-release --release "$BACK" --timeout "$ROLLBACK_WAIT" --interval 30 \
  || echo "::error title=未驗證到回退後的版本::${ROLLBACK_WAIT}s 內沒有等到 ${BACK} 換好，以下複驗測到的可能不是它。請確認 Argo CD 是否還停在前一次同步（docs/promote-prod.md「未驗證到新版」）。"
"${SMOKE[@]}" run --out "$OUT/smoke-after-rollback.json" --attempts 5 --interval "$INTERVAL" || true
if [ -s "$OUT/smoke-after-rollback.json" ]; then
  "${SMOKE[@]}" verdict --baseline "$BASELINE" --after "$OUT/smoke-after-rollback.json" \
    || echo "回退後仍有失敗的項目：問題不只在這次發版的內容，請人工查（回退本身已完成）。"
fi
echo "已自動回退 ${TAG}；smoke 結果在 artifacts 的 smoke-*.json。"
exit 1
