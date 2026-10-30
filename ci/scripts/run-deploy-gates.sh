#!/usr/bin/env bash
set -euo pipefail

# ─────────────────────────────────────────────────────────────────────────────
# run-deploy-gates.sh
#
# 部署清單側的合併 fast-gate runner：容量／配額、NetworkPolicy／路由、ArgoCD／平台守門。
# 檢查的對象是 infra/ 底下的清單（infra/k8s、infra/k8s-node-host、infra/keycloak）。
# 應用側（Dockerfile、後端／前端程式、CI 設定）的守門在 scripts/ci/run-app-gates.sh。
#
# 為什麼分兩個 runner：infra/ 之後要能整棵搬進 chepb-deploy，runner 與它呼叫的腳本
# 必須跟著 infra/ 走；應用側的檢查不得讀 infra/、部署側的檢查不得依賴 scripts/ci。
# 兩個 runner 仍由同一個 CI job（validate-kustomize）依序執行——拆 job 只會多一組
# image pull 與 runner slot 的開銷。
#
# 腳本位置：純部署側的守門都在 infra/ci/scripts/；只有下面「跨界檢查」區的兩支（Keycloak Theme Tokens、Postgres Image Sync）仍在 scripts/ci/，
# 它們同時讀 infra 與應用側，拆倉前要另行決定歸屬。
# ─────────────────────────────────────────────────────────────────────────────

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$REPO_ROOT"

echo "================================================================"
echo " 🚀 Running Deployment Manifest Gates"
echo "================================================================"

# Install pyyaml if running inside minimal python container
if ! python3 -c "import yaml" 2>/dev/null; then
  echo "Installing pyyaml..."
  pip install --quiet pyyaml || apk add --no-cache py3-yaml -q || true
fi

# run_check／run_checks_finish 見 _run_checks_lib.sh：失敗只記下來、全部跑完再彙總，忘了彙總也不會變綠燈。
# shellcheck source=infra/ci/scripts/_run_checks_lib.sh
source "$REPO_ROOT/infra/ci/scripts/_run_checks_lib.sh"

# 1. Capacity & Quota Headroom
run_check "Embedding Gate CPU Budget" python3 infra/ci/scripts/check-embedding-gate-capacity-cpu-budget.py
run_check "Staging Quota Headroom" python3 infra/ci/scripts/check-staging-quota-headroom.py
run_check "Staging Environment Override" python3 infra/ci/scripts/check-staging-environment-override.py
run_check "Prod Quota Headroom" python3 infra/ci/scripts/check-prod-quota-headroom.py
run_check "CNPG Storage Never Shrinks" python3 infra/ci/scripts/check-cnpg-storage-never-shrinks.py
run_check "Prod PVC Declared Capacity" python3 infra/ci/scripts/check-prod-pvc-capacity.py
run_check "PriorityClass Single Owner" python3 infra/ci/scripts/check-priorityclass-single-owner.py "$REPO_ROOT"

# 2. NetworkPolicy & Routing
run_check "Gateway Namespace References" python3 infra/ci/scripts/check-gateway-namespace-refs.py "$REPO_ROOT"
run_check "Manifest ConfigMap References" python3 infra/ci/scripts/check-manifest-refs.py "$REPO_ROOT"
# 這三支不給 overlay 參數：清單的單一真相在 infra/ci/scripts/_np_manifest_lib.py 的
# APP_OVERLAYS／INFRA_OVERLAYS，各腳本自己宣告適用哪一份。故意不在這裡重複貼一份
# 路徑——上一份 shell 端影子拷貝跟腳本介面（整棵樹 walk → kustomize render 單一
# overlay）跑不同步，曾直接把 gate 打壞（2026-09-09, MR!1526）。同一次也查出這裡
# 與 lefthook.yml 的涵蓋範圍本來就已經分岔：capability-labels 在 pre-push 跑四個
# overlay、在這裡只跑兩個，最後一道防線反而比 hook 窄。兩邊都改成不傳之後才真的一致。
run_check "NetworkPolicy Capability Labels" python3 infra/ci/scripts/check-np-capability-labels.py
run_check "Workload Connection Labels" python3 infra/ci/scripts/check-workload-connection-labels.py
# 轉換期安全：需要一個基準版本才有意義，CI 淺 clone 下由腳本自行解析
# （CI_MERGE_REQUEST_DIFF_BASE_SHA → origin/main），非 MR pipeline 會明示 SKIP。
run_check "NetworkPolicy Transition Safety" python3 infra/ci/scripts/check-np-transition-safety.py
run_check "Postgres Pooler Bypass" python3 infra/ci/scripts/check-postgres-pooler-bypass.py
run_check "HTTPRoute NP Ingress" python3 infra/ci/scripts/check-httproute-np-ingress.py "$REPO_ROOT/infra/k8s"
run_check "Workload Egress NP" python3 infra/ci/scripts/check-workload-egress-np.py

# 3. ArgoCD & Platform Guards
run_check "ArgoCD Sync Hook Safety" python3 infra/ci/scripts/check-argocd-sync-hook-jobs.py
run_check "ArgoCD AppProject Allowlist" python3 infra/ci/scripts/check-argocd-appproject-allowlist.py "$REPO_ROOT"
run_check "SealedSecret EncryptedData" python3 infra/ci/scripts/check-sealedsecret-encrypteddata.py "$REPO_ROOT"
run_check "Keycloak Theme Sync" python3 infra/ci/scripts/check-keycloak-theme-sync.py "$REPO_ROOT"
run_check "LiteLLM Config Sync" bash infra/ci/scripts/check-litellm-config.sh
run_check "CronJob Lifecycle Safety" python3 infra/ci/scripts/check-cronjob-lifecycle-safety.py
# containerd-image-prune 的保留視窗（對 Job TTL／reaper／kubelet image GC 上限）與腳本行為。
run_check "Containerd Prune Retention" python3 infra/ci/scripts/check-containerd-prune-retention.py

# 3.5 應用契約：清單必須滿足應用側發布的契約（backend/deploy-contract.json，由應用從程式推導）。
# 這是「應用發布契約、部署側驗證」的方向；拆倉後用 CHEPB_APP_CONTRACT 指向 release artifact。
run_check "App Deploy Contract Selftest" python3 infra/ci/scripts/check-app-deploy-contract.py --selftest
run_check "App Deploy Contract" python3 infra/ci/scripts/check-app-deploy-contract.py

# golden eval Job 範本的 env／標籤／掛載由 overlay replacements 從 chepb-backend 複製，
# 兩區各一份區塊；少一條 kustomize 照樣 build 成功，這支比對 render 結果。純部署側（只讀清單）。
run_check "Golden Eval Derives From Backend" python3 infra/ci/scripts/check-golden-eval-derives-from-backend.py

# 4. 跨界檢查：同時讀 infra/ 與應用側（待解耦，只剩兩支）
# 這兩支比對「部署清單」與「應用側的另一份來源」，拆倉後兩邊不在同一個 checkout：
#   - Keycloak Theme Tokens：登入主題是前端資產，拆倉時整包（含 chepb-tokens.css）跟著前端走較自然。
#   - Postgres Image Sync：CI 資料庫映像與正式區兩處各釘一份，由 Renovate 併成同一個 MR 升級；
#     若改走契約，Renovate 的 MR 會因契約需重產而變紅，拆倉時應改成 CI 取部署倉的釘選。
# 登入主題的色／圓角／字級／動效取自主 app 的 token 檔，不得手抄；gate 容器沒有 node_modules，
# Tailwind 色板數值沿用 chepb-tokens.css 既有的（升 Tailwind 時由本機 hook 重產，見腳本檔頭）。
run_check "Keycloak Theme Tokens" python3 scripts/ci/sync-keycloak-theme-tokens.py "$REPO_ROOT"
# 正式區與 CI 兩處的 Postgres 映像必須是同一張。
run_check "Postgres Image Sync" python3 scripts/ci/check-postgres-image-sync.py

run_checks_finish
