#!/usr/bin/env bash
# 手動 Job 腳本的每個 kubectl 呼叫都要帶 --context：current-context 是共用狀態，別的終端機會改到它，
# 沒帶就可能把 Job 建到別的叢集。用假的 kubectl 實跑各腳本、檢查收到的參數；不碰任何叢集。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

cat > "$T/kubectl" <<'SH'
#!/usr/bin/env bash
echo "$*" >> "$KUBECTL_LOG"
case " $* " in
  *" -f - "*) cat > /dev/null ;;
  *" get cronjob "*) echo "registry.invalid/backend:test" ;;
  *" get statefulset "*) echo "registry.invalid/clickhouse:test" ;;
  *" get configmap "*) echo "configmap/langfuse-ch-copy-script-test" ;;
  *" --dry-run=client "*) echo '{"spec":{"template":{"spec":{"containers":[{}]}}}}' ;;
esac
SH
chmod +x "$T/kubectl"

export PATH="$T:$PATH" KUBECONFIG=/dev/null KUBECTL_LOG="$T/calls"
unset KUBE_CONTEXT
[ "$(command -v kubectl)" = "$T/kubectl" ] || { echo "ERROR: 假的 kubectl 沒有蓋過真的" >&2; exit 1; }

failed=0
fail() { echo "✗ $*" >&2; failed=1; }

expect_context() { # <預期 context> <腳本> [參數...]
  local want="$1" script="$2"; shift 2
  local label="$script $*" bad
  : > "$KUBECTL_LOG"
  if ! bash "$ROOT/scripts/ops/$script" "$@" > "$T/out" 2>&1; then
    fail "${label}：腳本失敗"; cat "$T/out" >&2; return
  fi
  [ -s "$KUBECTL_LOG" ] || { fail "${label}：沒有任何 kubectl 呼叫"; return; }
  bad="$(grep -v -- "^--context ${want} " "$KUBECTL_LOG" || true)"
  [ -z "$bad" ] || fail "${label}：沒帶 --context ${want} 的呼叫：${bad}"
}

expect_refusal() { # <腳本> [參數...]：要失敗，且一次 kubectl 都不能呼叫
  local script="$1"; shift
  : > "$KUBECTL_LOG"
  if bash "$ROOT/scripts/ops/$script" "$@" > "$T/out" 2>&1; then fail "$script $*：應該拒絕執行"; fi
  [ ! -s "$KUBECTL_LOG" ] || fail "$script $*：拒絕前已呼叫 kubectl"
}

expect_context envcite-staging run-manual-kg-extraction.sh staging
expect_context twcc-prod       run-manual-kg-extraction.sh prod
# 省略環境不可默默落到 prod
expect_refusal run-manual-kg-extraction.sh

expect_context envcite-staging run-manual-interpretation-skos-reprocess.sh
expect_context twcc-prod       run-manual-interpretation-skos-reprocess.sh prod --reprocess

expect_context envcite-staging run-force-sync-moj.sh staging bk-test
expect_context twcc-prod       run-force-sync-moj.sh prod bk-test

expect_context envcite-staging run-langfuse-ch-reverse-copy.sh staging --yes
expect_context twcc-prod       run-langfuse-ch-reverse-copy.sh prod --yes
# 會寫入舊的 ClickHouse：沒帶 --yes 或省略環境都要在碰任何 kubectl 之前拒絕
expect_refusal run-langfuse-ch-reverse-copy.sh prod
expect_refusal run-langfuse-ch-reverse-copy.sh

# 本機 context 名稱不同時以 KUBE_CONTEXT 覆寫
KUBE_CONTEXT=other expect_context other run-manual-kg-extraction.sh staging

[ "$failed" -eq 0 ] || exit 1
echo "[check-ops-kube-context] OK"
