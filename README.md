# chepb-deploy

chepb 的 Kubernetes 部署清單，以 GitOps 管理：宣告式設定存放於 git，由 Argo CD 同步至叢集。規則見 [`AGENTS.md`](AGENTS.md)。

## 現況

| 環境 | 叢集 | 同步來源 | 新映像怎麼上線 |
|------|------|----------|----------------|
| staging | staging-server | 本庫 `main`（`clusters/staging/`） | Argo CD Image Updater 寫回 overlay，自動上線 |
| prod | TWCC | 本庫最高版本的 `prod/v*` tag（`clusters/prod/`） | 人按 `promote-prod`，見 [`docs/promote-prod.md`](docs/promote-prod.md) |

## 目錄結構

| 路徑 | 內容 |
|------|------|
| `apps/` | 應用工作負載（Backend、Frontend、Keycloak、LiteLLM、Embedding、Parse Worker 等）與各區 Langfuse 的 infra prereqs；Kustomize base／components／overlays |
| `infrastructure/` | 租戶自管的平台層：資料儲存、namespace、RBAC、網路；叢集共用的儲存類別、監控堆疊與平台告警在 `cluster-deploy`，節點的主機層設定在 `cluster-deploy` 的 `hosts/k8s-node/` |
| `clusters/` | 本庫在各叢集的 Argo CD 物件，見 [clusters/README.md](clusters/README.md) |
| `docs/` | 操作文件，索引見 [docs/README.md](docs/README.md) |
| `components/` | 跨層共用的 Kustomize Component（對外網域、git source URL） |
| `capacity/` | 叢集容量 profile，見 [capacity/README.md](capacity/README.md) |
| `ci/scripts/`、`ci/security/` | 部署門禁（容量與配額、NetworkPolicy、Argo CD、應用契約、LiteLLM 不變式、釘 digest 映像存在性）與 trivy 設定豁免政策；路徑常數集中在 `_paths.py` |
| `ci/schemas/` | kubeconform 使用的 vendored schema，見 [ci/schemas/README.md](ci/schemas/README.md) |
| `.github/workflows/` | CI、每週映像稽核、prod 晉升與回退；倉庫設定見 [docs/github-settings.md](docs/github-settings.md) |
| `ci/release/` | workflow 呼叫的發布腳本：prod 晉升與回退 |
| `tests/prometheus-rules/` | Prometheus 告警規則的單元測試，以 `run.sh` 執行 |
| `scripts/ops/` | 叢集操作腳本（本機重新封裝 Secret、容量同步、手動 Job、還原、叢集狀況速查 `chepb-check.sh`、上游 LLM structured output 檢查 `llm-structured-check.sh`） |
| `scripts/keycloak-bootstrap/` | Keycloak 管理 client 與初始管理員的冪等建立腳本，見 [scripts/keycloak-bootstrap/README.md](scripts/keycloak-bootstrap/README.md) |

`apps/` 與 `infrastructure/` 的分界：應用層放業務相關的 Deployment、Service、ConfigMap、Job、CronJob 與應用自己的告警規則（`apps/base/alerts/`）；資料儲存（PostgreSQL、Valkey、SeaweedFS）與網路屬平台層。

## Kustomize 結構

```
apps/
├── base/<unit>/       單一部署單元的通用資源，與環境無關
├── components/        可選功能模組（kind: Component），由 overlay 按需引用
└── overlays/<env>/    一個環境一個 overlay：namespace、image tag 與環境差異的 patch
    └── langfuse/      該區 Langfuse 的 infra prereqs（base/langfuse + 環境差異）
```

- 所有 overlay 直接繼承 `base/<unit>/`，不做 base 疊加。
- Image tag 只寫在 `overlays/<env>/kustomization.yaml` 的 `images:` 區塊；`base/` 不含環境特定的 tag。Image tag 為 content-addressed（含內容雜湊），僅在自身內容變動時才產生新 tag。
- ConfigMap 由 `configMapGenerator` 從單一來源產生，不維護重複副本。

## 部署流程

```
程式碼庫 main 合併
  → 程式碼庫 main 上 `ci` 全綠後建置映像（content-addressed tag）並推上 ghcr.io
  → staging：Argo CD Image Updater 偵測新 tag，把 apps/overlays/staging 的 images: commit 進本庫 main
    → Argo CD 依本庫 main 同步 staging
  → prod（驗收、晉升時由人按 promote-prod）：映像釘 digest → 契約實檢 → 晉升 commit 在 job 內過部署門禁
    → 直接推 main 並建 prod/vX.Y.Z → Argo CD 追最高的 prod/v* tag 同步 prod
```

- staging 追本庫 `main`；prod（`chepb-root` 與工作負載）追最高版本的 `prod/v*` tag，`main` 上的清單改動要等晉升才進 prod。清單變更走 PR。
- staging 只會收到程式碼庫 `main` 上 `ci` 全綠、且映像掃描與契約實檢都過才加 tag 的映像；每週 base 重建與手動觸發的 `build` 不等 `ci`（理由與取捨見 [`docs/decisions.md`](docs/decisions.md) D25）。
- 追溯某次部署：staging 看本庫 `main` 的 commit（Image Updater 的 commit 訊息列出映像與 tag）；prod 看 GitHub 的 Deployments（environment `production`）、Releases 與 `prod/v*` tag 的訊息。
- 晉升、回退、dry-run見 [`docs/promote-prod.md`](docs/promote-prod.md)，理由見 [`docs/decisions.md`](docs/decisions.md)。
- Image Updater 的設定、tag 規則與限制見 [`clusters/staging/image-updater.yaml`](clusters/staging/image-updater.yaml)；憑證見 [`docs/argocd-repository.md`](docs/argocd-repository.md)。

## CI

`.github/workflows/` 在 PR 驗證清單（`promote-prod` 晉升前對要發的 `main` commit 再驗一次），不套用。CI 只用一個 secret（`GHCR_TOKEN`），不依賴 GitHub App。倉庫設定（ruleset、environment、secrets）見 [`docs/github-settings.md`](docs/github-settings.md)：

| Workflow | 內容 |
|----------|------|
| `ci`（`pull_request`；`promote-prod` 以 `workflow_call` 呼叫） | `validate`：`ci/scripts/validate-kustomize.sh`（建置每個 build root、輸出 `rendered/`）、`ci/scripts/run-deploy-gates.sh`（部署門禁與各守門 `--selftest`）、抽出 PrometheusRule、`rendered/` 的 kubeconform 嚴格驗證、kube-linter（`.kube-linter.yaml`）、promtool（`promtool check rules` 與 `tests/prometheus-rules/*.test.yaml`）、trivy 的 K8s 設定掃描（CRITICAL/HIGH；豁免只走 `--ignore-policy ci/security/trivy-ignore.rego`，綁規則 ID＋資源，格式由 `check-trivy-ignore-policy.py` 守門，不用全域 `.trivyignore`）；`renovate-config`：動到 `renovate.jsonc` 時驗證；`ci-ok`：匯總，PR 看它一個即可（`main` 不設必要檢查，見 [`docs/github-settings.md`](docs/github-settings.md)）。工具以 `ci/tool-images.env` 釘 digest 的映像執行 |
| `audit`（每週排程、手動） | 重掃叢集實際在跑的映像（`list-deployed-images`、`scan-deployed-images`；自建五張由程式碼庫 container-scan 負責）。有可修復漏洞只出 warning，有映像掃不起來才紅燈 |
| `promote-prod`、`rollback-prod` | 手動執行（`workflow_dispatch`，environment `production`，內建 `GITHUB_TOKEN`）：晉升（staging 映像釘 digest、契約實檢、晉升 commit 在 job 內過部署門禁、直接推 `main` 並建 `prod/vX.Y.Z` 與 Release、smoke test；不掃描映像，掃描把關見 [`docs/promote-prod.md`](docs/promote-prod.md)）、回退；兩者都有 dry-run |

## 前提

| 工具 | 用途 |
|------|------|
| kubectl | `kubectl kustomize` 本機渲染；叢集存取 |
| kubeconform、kube-linter、promtool | 對應的 CI 檢查（promtool 可選） |
| python3 + pyyaml | 部署門禁 |
| gh（已登入，`gh auth refresh -s read:packages`） | 本機跑 `run-deploy-gates.sh` 時讀映像上的應用契約；或設環境變數 `GHCR_TOKEN` |
| sops、age、kubeseal | 管理 `.sops.yaml` 定義的加密來源檔、封裝 SealedSecret |

## 依賴程式碼庫的檔案

| 本庫 | 依賴 | 取得方式 |
|------|------|----------|
| `ci/scripts/check-app-deploy-contract.py`、`check-workload-connection-labels.py` | 應用契約（程式碼庫從程式推導） | 取自 overlay `images:` 所引用 backend 映像的 OCI label `tw.gov.chepb.deploy-contract`，經 ghcr.io 的 OCI API 讀取：CI 用 secret `GHCR_TOKEN`（`read:packages`），本機用已登入 gh 的 token。實檢的 overlay 列在 `_app_contract.CONTRACT_OVERLAYS`；backend 映像不在 ghcr.io 的 overlay 直接報錯 |
| `scripts/ops/run-golden-eval.sh` | 程式碼庫的 `backend/src/chepb/cli/golden_sets/` | 需在程式碼庫 checkout 中執行 |
| `scripts/ops/llm-structured-check.sh` | backend 映像內的 `chepb.shared.infrastructure.llm.client`、`classify_and_extract`、`prompts` 模組 | 在 staging backend pod 內用映像裡的程式碼執行；程式碼庫改名或搬移這些模組時要同步改 |

## Secrets

Secret 以 SealedSecret 形式納入版控；明文來源以 SOPS 加密，人只編輯加密來源檔，再**在本機**由腳本重新封裝（CI 不碰 age 私鑰，[`docs/reseal-prod-secret.md`](docs/reseal-prod-secret.md)）：

```bash
sops apps/overlays/<env>/sealed-secrets/.env.<env>.enc
bash scripts/ops/reseal-secrets.sh <env>
```

提交後由 Argo CD 套用。不將明文 Secret 提交進版控。
