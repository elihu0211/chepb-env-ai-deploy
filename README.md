# chepb-deploy

chepb 的 Kubernetes 部署清單，以 GitOps 管理：宣告式設定存放於 git，由 Argo CD 同步至叢集。規則見 [`AGENTS.md`](AGENTS.md)。

## 現況：測試區追本庫，正式區尚未切換

- 測試區（staging-server）的 Argo CD 從本庫 `main` 同步（`clusters/staging-server/`），新映像由 Argo CD Image Updater 寫回 overlay。
- 正式區（TWCC）仍從程式碼庫 [`thuaisse-lab/chepb-1150011621`](https://gitlab.com/thuaisse-lab/chepb-1150011621) 的 `infra/k8s/argocd-clusters/twcc` 同步；本庫的 `clusters/twcc/` 已指向本庫，切換時才生效。切換前以 `python3 ci/scripts/compare-legacy-render.py <程式碼庫 clone>` 確認正式區的清單與程式碼庫相同（`clusters/` 的 repoURL、path、targetRevision 為預期差異）。

本庫與程式碼庫 `infra/` 的目錄對應：

| 本庫 | 程式碼庫 `infra/` |
|------|-------------------|
| `apps/` | `k8s/apps/`（`apps/base/langfuse-prod` 改為 `apps/overlays/prod/langfuse`，測試區那份為 `apps/overlays/staging/langfuse`） |
| `infrastructure/` | `k8s/infrastructure/`（`overlays/prod/infra/` 已攤平進 `overlays/prod/`） |
| `clusters/base/`、`clusters/<站>/` | `k8s/argocd/`、`k8s/argocd-clusters/<站>/` |
| `components/`、`capacity/` | `k8s/components/`、`k8s/capacity/` |
| `ci/scripts/`、`ci/release/`、`ci/schemas/` | `delivery/scripts/`、`delivery/release/`、`k8s/schemas/` |
| `tests/prometheus-rules/`、`scripts/keycloak-bootstrap/` | `prometheus-rule-tests/`、`keycloak-bootstrap/` |

## 目錄結構

| 路徑 | 內容 |
|------|------|
| `apps/` | 應用工作負載（Backend、Frontend、Keycloak、LiteLLM、Embedding、Parse Worker 等）與各區 Langfuse 的 infra prereqs；Kustomize base／components／overlays |
| `infrastructure/` | 租戶自管的平台層：資料儲存、namespace、RBAC、網路；叢集共用的儲存類別、監控堆疊與平台告警在 `cluster-deploy`，節點與 CI runner 的主機層設定在 `cluster-deploy` 的 `hosts/` |
| `clusters/` | 本庫在各叢集的 Argo CD 物件，見 [clusters/README.md](clusters/README.md) |
| `docs/` | 操作文件，索引見 [docs/README.md](docs/README.md) |
| `components/` | 跨層共用的 Kustomize Component（對外網域、git source URL） |
| `capacity/` | 叢集容量 profile，見 [capacity/README.md](capacity/README.md) |
| `ci/scripts/` | 部署門禁（容量與配額、NetworkPolicy、Argo CD、應用契約）；路徑常數集中在 `_paths.py` |
| `ci/schemas/` | kubeconform 使用的 vendored schema，見 [ci/schemas/README.md](ci/schemas/README.md) |
| `ci/release/` | 發布腳本：staging 機密重新封裝（本庫 CI）；正式區的映像 tag、環境 tag、prod 晉升 MR（程式碼庫的 pipeline 使用） |
| `tests/prometheus-rules/` | Prometheus 告警規則的單元測試，以 `run.sh` 執行 |
| `scripts/ops/` | 叢集操作腳本（重新封裝 Secret、容量同步、手動 Job、還原） |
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
  → 程式碼庫 CI 建置映像（content-addressed tag）並推上 registry
  → Argo CD Image Updater 偵測新 tag，把 apps/overlays/staging 的 images: commit 進本庫 main
  → Argo CD 依本庫 main 同步 staging
```

- 應用層、平台層與 Argo CD 自身的 Application 都追本庫 `main`；清單變更走 MR。
- 追溯某次部署：本庫 `main` 的 commit（Image Updater 的 commit 訊息列出映像與 tag）。
- Image Updater 的設定、tag 規則與限制見 [`clusters/staging-server/image-updater.yaml`](clusters/staging-server/image-updater.yaml)；憑證見 [`docs/argocd-repository.md`](docs/argocd-repository.md)。
- 正式區切換前仍由程式碼庫的 `update-infra-prod` 經 `deploy/prod` tag 發布。

## CI

`.gitlab-ci.yml` 在 MR 與 `main` 上驗證清單，不套用：

| Job | 內容 |
|-----|------|
| `validate` | `ci/scripts/validate-kustomize.sh`（建置每個 build root、輸出 `rendered/`）、`ci/scripts/run-deploy-gates.sh`（部署門禁與各守門 `--selftest`）、抽出 PrometheusRule |
| `kubeconform` | `rendered/` 對 vendored schema 的嚴格驗證 |
| `kube-linter` | `rendered/`，設定在 `.kube-linter.yaml` |
| `promtool-rules` | `promtool check rules` 與 `tests/prometheus-rules/*.test.yaml` |
| `reseal-staging-secret` | `main` 上 `apps/overlays/staging/sealed-secrets/.env.staging.enc` 變更時重新封裝 staging 的 SealedSecret 並 commit 回 `main`（`ci/release/reseal-app-secret-commit.sh`）。需要 protected+masked 變數 `SOPS_AGE_KEY`，以及專案設定 CI/CD → Job token permissions 的 Allow Git push requests to the repository |

## 前提

| 工具 | 用途 |
|------|------|
| kubectl | `kubectl kustomize` 本機渲染；叢集存取 |
| kubeconform、kube-linter、promtool | 對應的 CI 檢查（promtool 可選） |
| python3 + pyyaml | 部署門禁 |
| glab（已登入） | 本機跑 `run-deploy-gates.sh` 時讀映像上的應用契約 |
| sops、age、kubeseal | 管理 `.sops.yaml` 定義的加密來源檔、封裝 SealedSecret |

## 依賴程式碼庫的檔案

| 本庫 | 依賴 | 取得方式 |
|------|------|----------|
| `ci/scripts/check-app-deploy-contract.py`、`check-workload-connection-labels.py` | 應用契約（程式碼庫從程式推導） | 取自 overlay `images:` 所引用 backend 映像的 OCI label `tw.gov.chepb.deploy-contract`，經 registry API 讀取：CI 用 `CI_JOB_TOKEN`（程式碼庫的 job token 允許清單含本庫），本機用已登入 glab 的 token。實檢的 overlay 列在 `_app_contract.CONTRACT_OVERLAYS` |
| `ci/release/*.sh`（`reseal-app-secret-commit.sh` 除外） | 正式區的發布腳本，在程式碼庫的 pipeline 內執行（`$CI_PROJECT_DIR`、`deploy/prod` tag） | 尚未在本庫使用 |
| `scripts/ops/check-staging-ready.sh` | 程式碼庫的 `scripts/ci/get-image-tag.sh` | 需在程式碼庫 checkout 中執行 |
| `scripts/ops/run-golden-eval.sh` | 程式碼庫的 `backend/src/chepb/cli/golden_sets/` | 需在程式碼庫 checkout 中執行 |
| `capacity/staging-server.yaml` 的 `gitlabCi.*` | 屬程式碼庫的 CI runner 容量檢查（`scripts/ci/check-node-memory-capacity.py`），它讀的是程式碼庫自己 `infra/k8s/capacity/` 那份 | 本庫的門禁不讀這個區塊 |

## Secrets

Secret 以 SealedSecret 形式納入版控；明文來源以 SOPS 加密，人只編輯加密來源檔，再由腳本重新封裝：

```bash
sops apps/overlays/<env>/sealed-secrets/.env.<env>.enc
bash scripts/ops/reseal-secrets.sh <env>
```

提交後由 Argo CD 套用。不將明文 Secret 提交進版控。
