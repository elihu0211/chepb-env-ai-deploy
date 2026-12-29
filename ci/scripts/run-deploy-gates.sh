#!/usr/bin/env bash
set -euo pipefail

# ─────────────────────────────────────────────────────────────────────────────
# run-deploy-gates.sh
#
# 部署清單的合併 fast-gate runner：容量／配額、NetworkPolicy／路由、Argo CD／平台守門、
# 應用契約。CI 的 validate job 在 validate-kustomize.sh 之後執行它。
#
# 應用側的事實（上傳上限、Postgres 測試映像…）一律經應用契約取得：契約隨 backend 映像的
# OCI label 發布，_app_contract.CONTRACT_OVERLAYS 的每個 overlay 驗它所引用的那張映像。
# ─────────────────────────────────────────────────────────────────────────────

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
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
# shellcheck source=ci/scripts/_run_checks_lib.sh
source "$REPO_ROOT/ci/scripts/_run_checks_lib.sh"

# 0. 守門自測：會靜默失效的是守門的模型邊界，各腳本以 --selftest 釘住。判準是「檔案裡出現
#    --selftest」，新增守門不必登記；只在註解提到卻沒實作的會失敗，刻意如此。
#    run-*.sh 是呼叫別人的 runner，檔內的 --selftest 是傳給別人的旗標，排除。
for f in ci/scripts/*.py ci/scripts/*.sh ci/release/*.py ci/release/*.sh; do
  case "$f" in ci/scripts/run-*.sh) continue ;; esac
  grep -q -- '--selftest' "$f" || continue
  case "$f" in
    *.py) run_check "Selftest $(basename "$f")" python3 "$f" --selftest ;;
    *.sh) run_check "Selftest $(basename "$f")" bash "$f" --selftest ;;
  esac
done

# 1. Capacity & Quota Headroom
run_check "Embedding Gate CPU Budget" python3 ci/scripts/check-embedding-gate-capacity-cpu-budget.py
run_check "Staging Quota Headroom" python3 ci/scripts/check-staging-quota-headroom.py
run_check "Staging Environment Override" python3 ci/scripts/check-staging-environment-override.py
run_check "Prod Quota Headroom" python3 ci/scripts/check-prod-quota-headroom.py
run_check "CNPG Storage Never Shrinks" python3 ci/scripts/check-cnpg-storage-never-shrinks.py
run_check "Prod PVC Declared Capacity" python3 ci/scripts/check-prod-pvc-capacity.py
run_check "PriorityClass Single Owner" python3 ci/scripts/check-priorityclass-single-owner.py "$REPO_ROOT"

# 2. NetworkPolicy & Routing
run_check "Gateway Namespace References" python3 ci/scripts/check-gateway-namespace-refs.py "$REPO_ROOT"
run_check "Manifest ConfigMap References" python3 ci/scripts/check-manifest-refs.py "$REPO_ROOT"
# 這三支不給 overlay 參數：清單的單一真相在 ci/scripts/_np_manifest_lib.py 的
# APP_OVERLAYS／INFRA_OVERLAYS，各腳本自己宣告適用哪一份；不要在這裡另貼一份路徑
# （影子拷貝跟腳本介面跑不同步，曾直接把 gate 打壞，2026-09-09）。
run_check "NetworkPolicy Capability Labels" python3 ci/scripts/check-np-capability-labels.py
run_check "Workload Connection Labels" python3 ci/scripts/check-workload-connection-labels.py
# 轉換期安全：需要一個基準版本才有意義，CI 淺 clone 下由腳本自行解析
# （PR_BASE_SHA → origin/main），非 PR 的執行（push 到 main）會明示 SKIP。
run_check "NetworkPolicy Transition Safety" python3 ci/scripts/check-np-transition-safety.py
run_check "HTTPRoute NP Ingress" python3 ci/scripts/check-httproute-np-ingress.py "$REPO_ROOT"
# 前端 CSP 只由 Gateway 送出，兩區各寫一份：兩區必須相同，script-src 含 'wasm-unsafe-eval'（pdf.js 的
# WebAssembly 解碼）且整份不含 'unsafe-eval'。缺了它掃描檔的預覽整片空白，只在瀏覽器 console 留一行錯誤。
run_check "Frontend CSP" python3 ci/scripts/check-frontend-csp.py
# 後端的 OpenAPI 規格與互動文件不經 Gateway 公開。
run_check "HTTPRoute API Schema" python3 ci/scripts/check-httproute-api-schema.py "$REPO_ROOT"
run_check "Workload Egress NP" python3 ci/scripts/check-workload-egress-np.py

# 3. ArgoCD & Platform Guards
run_check "ArgoCD Sync Hook Safety" python3 ci/scripts/check-argocd-sync-hook-jobs.py
run_check "ArgoCD AppProject Allowlist" python3 ci/scripts/check-argocd-appproject-allowlist.py "$REPO_ROOT"
# 本庫的 git URL 每環境只在 clusters/<env>/git-source.yaml 寫一次，其餘由 replacements 灌入（D17）。驗渲染結果：
# 每個 repoURL 都被該環境 AppProject 的 sourceRepos 涵蓋、同一倉庫只有一種 URL 形式。看不到叢集上的 repo 憑證與
# 平台層 AppProject default（跨倉契約，見 docs/decisions.md D17）；2026-11-10 prod 事故的本庫那一半。
run_check "ArgoCD Source Repos" python3 ci/scripts/check-argocd-source-repos.py "$REPO_ROOT"
# Application 的 chart 來源由叢集上的 repo-server 渲染，kustomize 門禁看不到；chart 升版（Renovate）只改
# targetRevision，CI 照綠、合併後 Argo 才渲染失敗（2026-11-16 langfuse v2）。這裡先用同樣的 values 渲染一次。
run_check "Helm Chart Renders" python3 ci/scripts/check-helm-chart-render.py "$REPO_ROOT"
run_check "SealedSecret EncryptedData" python3 ci/scripts/check-sealedsecret-encrypteddata.py "$REPO_ROOT"
# chepb-infra-secret（Keycloak 管理員、DB 管理帳號、Valkey 密碼）只逐鍵引用；envFrom 整包注入會讓每個行程都拿到。
run_check "Infra Secret Not Injected" python3 ci/scripts/check-infra-secret-not-injected.py
run_check "LiteLLM Config Sync" bash ci/scripts/check-litellm-config.sh
run_check "LiteLLM Invariants" python3 ci/scripts/check-litellm-invariants.py
run_check "Trivy Ignore Policy Format" python3 ci/scripts/check-trivy-ignore-policy.py
run_check "CronJob Lifecycle Safety" python3 ci/scripts/check-cronjob-lifecycle-safety.py
run_check "Workload Runtime Expectations" python3 ci/scripts/check-workload-runtime-expectations.py
# ServiceMonitor 比不到 Service 時 Prometheus 不報錯，targets 就是 0、連 up==0 告警也不會響；
# 這支比對渲染結果的 selector／endpoint port 與 Service 的 metadata.labels／ports。
run_check "ServiceMonitor Targets" python3 ci/scripts/check-servicemonitor-targets.py
# staging `images:` 裡沒有工作負載在用的條目，kustomize 不報錯，但 promote-prod 會去 registry 解析它的 tag，
# tag 不在就整支晉升 404（2026-11-05 gotenberg）。
run_check "Dead Image Overrides" python3 ci/scripts/check-dead-image-overrides.py
# repo 內不得再出現舊託管平台的字樣（文件、註解、檔名都算）。
run_check "No Legacy Platform References" python3 ci/scripts/check-no-legacy-platform.py

# 3.5 應用契約：清單必須滿足各 overlay 所引用映像的契約。
run_check "App Deploy Contract" python3 ci/scripts/check-app-deploy-contract.py
# 釘 digest 的本專案映像必須仍在 registry（pod 拉的是 digest；2026-10-12 事故）。認證同應用契約（`GHCR_TOKEN`，見 _registry.py）。
run_check "Pinned Image Digests Exist" python3 ci/scripts/check-pinned-image-digests-exist.py

# golden eval Job 範本的 env／標籤／掛載由 overlay replacements 從 chepb-backend 複製，
# 兩區各一份區塊；少一條 kustomize 照樣 build 成功，這支比對 render 結果。純部署側（只讀清單）。
run_check "Golden Eval Derives From Backend" python3 ci/scripts/check-golden-eval-derives-from-backend.py
# 預拉的 env 必須是工作負載改寫後的映像，而且腳本用 ctr --local 續傳。抄漏時 kustomize 照樣成功。
run_check "Prefetch Image Refs" python3 ci/scripts/check-prefetch-image-refs.py
# promote-prod 的 smoke test 等「這一版換好了」才開始驗；訊號提早出現或路徑對不上，測到的就是舊版（D41）。
run_check "Release Signal" python3 ci/scripts/check-release-signal.py

# 手動 Job 腳本的 kubectl 呼叫都帶 --context（假的 kubectl 實跑，不碰叢集）。
run_check "Ops Scripts Kube Context" bash ci/scripts/check-ops-kube-context.sh

# 4. 合併流程：main 沒有必要檢查，ci.yml 的 automerge job 是唯一的自動合併路徑（假的 gh 實跑，不碰 GitHub）。
run_check "Automerge Reads Live Labels" python3 ci/scripts/check-automerge-job.py

run_checks_finish
