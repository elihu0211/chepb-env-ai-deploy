#!/usr/bin/env bash
# Validate every Kustomize build root via `kubectl kustomize`.
# Fails CI if any overlay cannot build (YAML error, missing resource,
# strategic merge conflict, duplicate keys, etc.).
#
# Always-run on every MR and main push (no `changes:` filter), because
# MR pipelines diff against the merge base, not target HEAD — concurrent
# main commits could break overlays without our MR touching them.
#
# Discovery（依目錄慣例與 Application 動態找，不 hardcode 清單）：
#   1. 環境級 overlay：apps/overlays/<env>、infrastructure/overlays/<env>。
#   2. Argo CD Application 直接部署、不走 overlays/ 慣例的目錄：clusters/*/application-*.yaml
#      的 spec.source(s).path（例：各站的 Langfuse → apps/overlays/<env>/langfuse）。
#   3. 各站的 Argo CD overlay：clusters/<站>/。
#   Application 的 path 仍是程式碼庫的 infra/k8s/...，經 `_paths.py local-source` 換成本庫路徑。
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

ROOT="${CI_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"
cd "$ROOT"

if [ -x /usr/bin/find ]; then
  FIND_BIN="/usr/bin/find"
elif [ -x /bin/find ]; then
  FIND_BIN="/bin/find"
else
  FIND_BIN="$(command -v find)"
fi

if [ -x /usr/bin/grep ]; then
  GREP_BIN="/usr/bin/grep"
elif [ -x /bin/grep ]; then
  GREP_BIN="/bin/grep"
else
  GREP_BIN="$(command -v grep)"
fi

# Argo CD 的 source path（stdin，一行一條）→ 本庫路徑。
local_source() { python3 ci/scripts/_paths.py local-source; }

# 1. 只抓環境級 overlay（overlays/ 的直接子目錄）。子模組（如 overlays/prod/gateway）由
#    環境級 overlay 以 resources: 引入，單獨建置會因缺 base 失敗。
OVERLAYS=()
while IFS= read -r line; do OVERLAYS+=("$line"); done < <(
  "$FIND_BIN" apps infrastructure -mindepth 2 -maxdepth 2 -type d -path '*/overlays/*' \
    \( -exec test -f '{}/kustomization.yaml' \; -o -exec test -f '{}/kustomization.yml' \; \) \
    -print | sort
)

# 2. Application 直接部署的目錄。`test -f kustomization.yaml` 排除 Helm chart 來源
#    （如 vendor/sealed-secrets-chart，沒有 kustomization.yaml）。
# [[:space:]] not \s — BSD sed (macOS) doesn't support \s; GNU sed silently no-ops.
while IFS= read -r p; do
  if [ -f "$p/kustomization.yaml" ] || [ -f "$p/kustomization.yml" ]; then
    OVERLAYS+=("$p")
  fi
done < <(
  "$GREP_BIN" -h '^[[:space:]]*-\{0,1\}[[:space:]]*path:[[:space:]]*infra/k8s/' \
    clusters/*/application-*.yaml 2>/dev/null \
    | sed -E 's/^[[:space:]]*-?[[:space:]]*path:[[:space:]]*//' | sort -u | local_source
)

# 3. 各站的 Argo CD overlay（含 clusters/base）。maxdepth 2：站內子目錄若是 Application 的
#    部署目標也一併建置（2026-09-05：只抓站根曾讓正式區 5 條路徑從不進 rendered/，
#    kubeconform／kube-linter 全綠是因為沒看見）。沒有 kustomization 的中間目錄自動略過。
#    overlay 與 clusters/base 平行而非子目錄：kustomize 的 root-cycle 偵測不允許 overlay
#    位於自己 base 的子目錄。
while IFS= read -r line; do OVERLAYS+=("$line"); done < <(
  "$FIND_BIN" clusters -mindepth 1 -maxdepth 2 -type d \
    \( -exec test -f '{}/kustomization.yaml' \; -o -exec test -f '{}/kustomization.yml' \; \) \
    -print 2>/dev/null | sort
)

# De-dup (macOS ships bash 3.2 — no mapfile/readarray).
DEDUPED=()
while IFS= read -r line; do DEDUPED+=("$line"); done < <(printf '%s\n' "${OVERLAYS[@]}" | sort -u)
OVERLAYS=("${DEDUPED[@]}")

if [ "${#OVERLAYS[@]}" -eq 0 ]; then
  echo "❌ No overlays discovered under {apps,infrastructure}/overlays/* or clusters/*"
  echo "   Expected at least one directory with kustomization.yaml"
  exit 1
fi

echo "Discovered ${#OVERLAYS[@]} overlay(s):"
printf '  • %s\n' "${OVERLAYS[@]}"
echo ""

# Optional: emit each overlay's rendered manifest to $RENDER_OUT so downstream
# CI jobs (kubeconform / kube-linter) can lint the *final* output
# without re-running `kubectl kustomize` (which needs --enable-helm + network).
# One rendered file per overlay, named after the slashes-to-underscores path.
RENDER_OUT="${RENDER_OUT:-}"
if [ -n "$RENDER_OUT" ]; then
  mkdir -p "$RENDER_OUT"
  echo "Rendered manifests → $RENDER_OUT/"
  echo ""
fi

# 反向自檢用：累積所有「渲染後的 Application 宣告要部署」的 path（已換成本庫路徑）。
DECLARED="$(mktemp)"
trap 'rm -f "$DECLARED"' EXIT

failed=0
for overlay in "${OVERLAYS[@]}"; do
  echo "─── Validating $overlay ───"
  # Capture stdout+stderr in one pass; `if cmd` shields `set -e` (POSIX).
  if output=$(kubectl kustomize --enable-helm "$overlay" 2>&1); then
    echo "OK"
    if [ -n "$RENDER_OUT" ]; then
      printf '%s\n' "$output" > "$RENDER_OUT/$(printf '%s' "$overlay" | tr '/' '_').yaml"
    fi
    # 讀「渲染後」的輸出而不是 grep 原始檔：path 可能由站台 overlay 的 patch 注入，
    # build 完才看得到。`-?`：kustomize 把 sources 陣列序列化成 `- path: ...`。
    printf '%s\n' "$output" \
      | grep -hoE '^[[:space:]]*-?[[:space:]]*path:[[:space:]]*infra/k8s/[A-Za-z0-9._/-]+' \
      | sed -E 's/.*path:[[:space:]]*//' | local_source >> "$DECLARED" || true
  else
    echo "FAIL: $overlay"
    echo "$output" | tail -20
    failed=$((failed + 1))
  fi
done

# ── 反向自檢：有被 Application 宣告、卻不在 OVERLAYS 裡的路徑 ────────────────
# 上面的探索規則都是「從慣例推出清單」，漏掉時的症狀是靜默全綠。這一段反過來問：
# Argo CD 實際會部署的東西，有沒有哪一項不在我們掃描的清單裡。
#
# 判準是文字比對而非 YAML 語意：ConfigMap 內嵌文字若寫了「path: infra/k8s/...」會誤報成
# 未覆蓋。真遇到時把那條路徑加進 OVERLAYS 或改寫該文字，不要拿掉這道檢查。
uncovered=0
while IFS= read -r p; do
  [ -z "$p" ] && continue
  # 沒有 kustomization.yaml 的是 Helm chart 來源，沿用第 2 條規則同一個豁免判準。
  if [ ! -f "$p/kustomization.yaml" ] && [ ! -f "$p/kustomization.yml" ]; then
    continue
  fi
  covered=0
  for o in "${OVERLAYS[@]}"; do
    [ "$o" = "$p" ] && { covered=1; break; }
  done
  if [ "$covered" -eq 0 ]; then
    echo "❌ NOT SCANNED: $p"
    echo "   有 Argo CD Application 宣告要部署這條路徑，但它不在 OVERLAYS 清單內，"
    echo "   代表 kubeconform／kube-linter 都看不到它。"
    uncovered=$((uncovered + 1))
  fi
done < <(sort -u "$DECLARED")

if [ "$failed" -gt 0 ]; then
  echo "❌ $failed overlay(s) failed kustomize build"
  exit 1
fi
if [ "$uncovered" -gt 0 ]; then
  echo "❌ $uncovered declared path(s) not covered by manifest scanning"
  exit 1
fi
echo "✓ All ${#OVERLAYS[@]} overlays valid（另有 $(sort -u "$DECLARED" | wc -l | tr -d ' ') 條 Application 宣告路徑全部在掃描範圍內）"
