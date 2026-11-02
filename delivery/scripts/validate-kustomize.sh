#!/usr/bin/env bash
# Validate every Kustomize overlay via `kubectl kustomize`.
# Fails CI if any overlay cannot build (YAML error, missing resource,
# strategic merge conflict, duplicate keys, etc.).
#
# Always-run on every MR and main push (no `changes:` filter), because
# MR pipelines diff against the merge base, not target HEAD — concurrent
# main commits could break overlays without our MR touching infra/k8s/.
#
# Discovery:
#   Auto-find every directory matching `infra/k8s/**/overlays/*` that
#   contains `kustomization.yaml` (or `.yml`). 不再 hardcode 清單，
#   避免新增/刪除 overlay 時 script 漂移（per !36 root cause）。
#
#   加上：不走 overlays/ 慣例、但被 ArgoCD Application 直接部署的 base 目錄
#   （例：infra/k8s/infrastructure/base/priorityclasses，被
#   application-platform-priorityclasses.yaml 直接引用）——這類目錄若漏抓會完全
#   跳過 kustomize build 驗證（2026-07-03 稽核發現）。從 application-*.yaml 的
#   spec.source(s).path 動態取得，同樣不 hardcode 清單。
#
# See openspec/changes/harden-gitlab-ci/ for design rationale.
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

# 只抓「環境級」overlay（如 overlays/prod）— 即 `overlays/` 的直接子目錄。
# 子模組（如 overlays/prod/nginx-gateway-fabric）會被環境級 overlay 透過 resources: import，
# 不該獨立驗證（會因缺 base 而 build 失敗）。
#
# `find` 的 depth 從搜尋根（infra/k8s）算起為 0：
#   infra/k8s/<group>            = depth 1
#   infra/k8s/<group>/overlays   = depth 2
#   infra/k8s/<group>/overlays/<env>      = depth 3   ← 環境級（要驗證）
#   infra/k8s/<group>/overlays/<env>/<sub> = depth 4  ← 子模組（排除）
# 所以用 `-mindepth 3 -maxdepth 3` 鎖在環境級。
OVERLAYS=()
while IFS= read -r line; do OVERLAYS+=("$line"); done < <(
  "$FIND_BIN" infra/k8s -mindepth 3 -maxdepth 3 -type d -path '*/overlays/*' \
    \( -exec test -f '{}/kustomization.yaml' \; -o -exec test -f '{}/kustomization.yml' \; \) \
    -print | sort
)

# ArgoCD Application 直接部署、不走 overlays/ 慣例的 base 目錄（例：ci/base/ci-core）。
# 從 application-*.yaml 的 `spec.source(s).path:` 欄位取得（每個檔案恰好一個，非 Helm
# chart 來源的 Application 才有這個欄位）；用 `test -f kustomization.yaml` 自動排除
# Helm chart 目錄（如 sealed-secrets/chart，沒有 kustomization.yaml）。
# [[:space:]] not \s — BSD sed (macOS, used by local lefthook runs) doesn't support \s;
# GNU sed (CI Linux container) does, but silently no-ops instead of erroring, so this
# broke local validation without ever failing CI (caught by testing locally before commit).
while IFS= read -r p; do
  if [ -f "$p/kustomization.yaml" ] || [ -f "$p/kustomization.yml" ]; then
    OVERLAYS+=("$p")
  fi
# argocd-clusters/*/application-*.yaml 也是 path 的來源（2026-09-05 補）：今天這些
# Application 指向的目錄全都落在 argocd-clusters 第二層、已被下方放寬後的 find 接住，
# 但只要哪天有一支 per-cluster Application 指到 argocd-clusters 以外的目錄，find 那條
# 規則就完全掃不到，只有這一條接得住。加上之後 OVERLAYS 集合不變，屬純粹的雙保險。
done < <(
  "$GREP_BIN" -h '^[[:space:]]*path:[[:space:]]*infra/k8s/' \
    infra/k8s/argocd/application-*.yaml \
    infra/k8s/argocd-clusters/*/application-*.yaml 2>/dev/null \
    | sed 's/^[[:space:]]*path:[[:space:]]*//' | sort -u
)

# 各叢集專屬的 argocd bootstrap overlay（root-cycle 限制不能放在 argocd/overlays/ 下，
# 見 argocd-clusters/staging-server/kustomization.yaml 檔頭說明）；同樣依目錄慣例動態找，
# 未來新增 argocd-clusters/twcc/ 等會自動納入。
#
# maxdepth 2 而非 1（2026-09-05）：per-cluster 的 Application 放在
# argocd-clusters/<cluster>/application-*.yaml，它們指向的目標目錄落在第二層
# （argocd-clusters/twcc/argocd-sync-watchdog 之類），maxdepth 1 只抓得到 cluster
# root 本身。實測後果：twcc/{argocd-sync-watchdog,cni-portmap-installer,
# internal-access-proxy,monitoring-secrets} 與 staging-server/argocd-sync-watchdog
# 這 5 條路徑被 ArgoCD 實際部署到兩座叢集（含正式區 TWCC），卻從不進 rendered/，
# 於是 kubeconform／kube-linter／trivy-config 三支全部掃不到——閘門「全綠」是因為
# 它沒看見這些檔案，不是因為這些檔案合格。
# （這 5 條路徑仍在 run-deploy-gates.sh／run-app-gates.sh 的自訂檢查的覆蓋內，缺口精確
#  地就是上述三支掃描器。）
# 既有的 test -f kustomization 守衛會自動略過沒有 kustomization 的中間目錄，
# 放寬 depth 不會誤抓。
while IFS= read -r line; do OVERLAYS+=("$line"); done < <(
  "$FIND_BIN" infra/k8s/argocd-clusters -mindepth 1 -maxdepth 2 -type d \
    \( -exec test -f '{}/kustomization.yaml' \; -o -exec test -f '{}/kustomization.yml' \; \) \
    -print 2>/dev/null | sort
)

# De-dup (macOS ships bash 3.2 — no mapfile/readarray — reuse the same read-loop pattern
# as the rest of this file for portability with local `lefthook` runs).
DEDUPED=()
while IFS= read -r line; do DEDUPED+=("$line"); done < <(printf '%s\n' "${OVERLAYS[@]}" | sort -u)
OVERLAYS=("${DEDUPED[@]}")

if [ "${#OVERLAYS[@]}" -eq 0 ]; then
  echo "❌ No overlays discovered under infra/k8s/**/overlays/*"
  echo "   Expected at least one directory with kustomization.yaml"
  exit 1
fi

echo "Discovered ${#OVERLAYS[@]} overlay(s):"
printf '  • %s\n' "${OVERLAYS[@]}"
echo ""

# Optional: emit each overlay's rendered manifest to $RENDER_OUT so downstream
# CI jobs (kubeconform / kube-linter / trivy config) can lint the *final* output
# without re-running `kubectl kustomize` (which needs --enable-helm + network).
# One rendered file per overlay, named after the slashes-to-underscores path.
RENDER_OUT="${RENDER_OUT:-}"
if [ -n "$RENDER_OUT" ]; then
  mkdir -p "$RENDER_OUT"
  echo "Rendered manifests → $RENDER_OUT/"
  echo ""
fi

# 反向自檢用：累積所有「渲染後的 Application 宣告要部署」的 infra/k8s path。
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
    # 必須讀「渲染後」的輸出而不是 grep 原始檔：argocd-clusters/twcc 的
    # monitoring-secrets 不是任何 application-*.yaml 的 path 欄位，而是該叢集
    # kustomization.yaml 用 JSON6902 patch 把 value 塞進 kube-prometheus-stack 的
    # spec.sources[0].path，只有 build 完才看得到。
    # `-\?` 是必要的：kustomize 把 sources 陣列序列化成 `- path: ...`，少了它就漏掉
    # 上述那一條（本機實測確認）。
    printf '%s\n' "$output" \
      | grep -hoE '^[[:space:]]*-?[[:space:]]*path:[[:space:]]*infra/k8s/[A-Za-z0-9._/-]+' \
      | sed -E 's/.*path:[[:space:]]*//' >> "$DECLARED" || true
  else
    echo "FAIL: $overlay"
    echo "$output" | tail -20
    failed=$((failed + 1))
  fi
done

# ── 反向自檢：有被 Application 宣告、卻不在 OVERLAYS 裡的路徑 ────────────────
# 上面的三條探索規則都是「從慣例推出清單」，漏掉時的症狀是靜默全綠（2026-09-05 的
# 5 條 per-cluster 路徑正是這樣漏了不知多久）。這一段反過來問：ArgoCD 實際會部署的
# 東西，有沒有哪一項不在我們掃描的清單裡。
#
# 判準是文字比對而非 YAML 語意：若日後有人在 ConfigMap 內嵌的腳本或說明文字裡寫下
# 「path: infra/k8s/...」，這裡會誤報成未覆蓋。真遇到時的正解是把那條路徑加進
# OVERLAYS 或改寫該文字，不要拿掉這道檢查。
uncovered=0
while IFS= read -r p; do
  [ -z "$p" ] && continue
  # 沒有 kustomization.yaml 的是 Helm chart 來源（如 sealed-secrets/chart），
  # 沿用第 2 條規則同一個豁免判準。
  if [ ! -f "$p/kustomization.yaml" ] && [ ! -f "$p/kustomization.yml" ]; then
    continue
  fi
  covered=0
  for o in "${OVERLAYS[@]}"; do
    [ "$o" = "$p" ] && { covered=1; break; }
  done
  if [ "$covered" -eq 0 ]; then
    echo "❌ NOT SCANNED: $p"
    echo "   有 ArgoCD Application 宣告要部署這條路徑，但它不在 OVERLAYS 清單內，"
    echo "   代表 kubeconform／kube-linter／trivy-config 都看不到它。"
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
