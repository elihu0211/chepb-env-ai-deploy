# chepb-deploy

chepb 的 Kubernetes 部署清單，以 GitOps 管理：宣告式設定存放於 git，由 Argo CD 同步至叢集。規則見 [`AGENTS.md`](AGENTS.md)。

## 現況：叢集尚未切換到本庫

兩座叢集的 Argo CD 目前仍從程式碼庫 [`thuaisse-lab/chepb-1150011621`](https://gitlab.com/thuaisse-lab/chepb-1150011621) 的 `infra/k8s/` 同步：`clusters/` 裡 Application／ApplicationSet 的 `repoURL`、`path` 與 `components/git-source` 都還指向那裡。本庫是同一份清單換到新目錄後的結果，渲染與程式碼庫逐位元組相同，以 `python3 ci/scripts/compare-legacy-render.py <程式碼庫 clone>` 驗證。

| 本庫 | 程式碼庫 `infra/` |
|------|-------------------|
| `apps/` | `k8s/apps/`（`apps/base/langfuse-prod` 改為 `apps/overlays/prod/langfuse`，測試區那份為 `apps/overlays/staging/langfuse`） |
| `infrastructure/` | `k8s/infrastructure/`（`overlays/prod/infra/` 已攤平進 `overlays/prod/`） |
| `clusters/base/`、`clusters/<站>/` | `k8s/argocd/`、`k8s/argocd-clusters/<站>/` |
| `components/`、`capacity/` | `k8s/components/`、`k8s/capacity/` |
| `vendor/sealed-secrets-chart/` | `k8s/sealed-secrets/chart/` |
| `ci/scripts/`、`ci/release/`、`ci/schemas/` | `delivery/scripts/`、`delivery/release/`、`k8s/schemas/` |
| `tests/prometheus-rules/`、`scripts/keycloak-bootstrap/`、`hosts/` | `prometheus-rule-tests/`、`keycloak-bootstrap/`、`hosts/` |

## 目錄結構

| 路徑 | 內容 |
|------|------|
| `apps/` | 應用工作負載（Backend、Frontend、Keycloak、LiteLLM、Embedding、Parse Worker 等）與各區 Langfuse 的 infra prereqs；Kustomize base／components／overlays |
| `infrastructure/` | 租戶自管的平台層：資料儲存、namespace、RBAC、網路、儲存類別；叢集共用的監控堆疊與平台告警在 `cluster-deploy` |
| `clusters/` | 本庫在各叢集的 Argo CD 物件，見 [clusters/README.md](clusters/README.md) |
| `components/` | 跨層共用的 Kustomize Component（對外網域、git source URL） |
| `capacity/` | 叢集容量 profile，見 [capacity/README.md](capacity/README.md) |
| `ci/scripts/` | 部署門禁（容量與配額、NetworkPolicy、Argo CD、應用契約）；路徑常數集中在 `_paths.py` |
| `ci/schemas/` | kubeconform 使用的 vendored schema，見 [ci/schemas/README.md](ci/schemas/README.md) |
| `ci/release/` | 發布腳本：更新 overlay 映像 tag、移動環境 tag、prod 晉升 MR（由程式碼庫的 pipeline 使用） |
| `tests/prometheus-rules/` | Prometheus 告警規則的單元測試，以 `run.sh` 執行 |
| `scripts/ops/` | 叢集操作腳本（重新封裝 Secret、容量同步、手動 Job、還原） |
| `scripts/keycloak-bootstrap/` | Keycloak 管理 client 與初始管理員的冪等建立腳本，見 [scripts/keycloak-bootstrap/README.md](scripts/keycloak-bootstrap/README.md) |
| `hosts/k8s-node/`、`hosts/ci-runner/` | 節點與 CI runner 主機層設定（不屬 GitOps），見 [hosts/k8s-node/README.md](hosts/k8s-node/README.md)、[hosts/ci-runner/README.md](hosts/ci-runner/README.md) |
| `vendor/sealed-secrets-chart/` | Vendored Sealed Secrets Helm chart（上游文件見其 `README.md`） |

`apps/` 與 `infrastructure/` 的分界：應用層放業務相關的 Deployment、Service、ConfigMap、Job、CronJob 與應用自己的告警規則（`apps/base/alerts/`）；資料儲存（PostgreSQL、Valkey、SeaweedFS）、網路與儲存類別屬平台層。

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

叢集目前追蹤程式碼庫（見「現況」），流程由程式碼庫的 pipeline 驅動：

```
程式碼庫 main 合併
  → CI 建置映像（content-addressed tag）並掃描
  → update-infra-staging（自動）  寫入 staging 的 image tag → 移動 deploy/staging tag
  → update-infra-prod（手動）     經 MR 寫入 prod 的 image tag → 移動 deploy/prod tag
  → Argo CD 偵測 tag 移動，同步對應環境
```

- 應用層的 Application 追蹤程式碼庫的 `deploy/<env>` **tag**，平台層與 Argo CD 自身的 Application 追蹤 `main`。
- 追溯某次部署的來源：`deploy/<env>` tag 所指 commit 的 `Source-Commit`／`Pipeline-Id` trailer。不手動移動 `deploy/*` tag。

## CI

`.gitlab-ci.yml` 在 MR 與 `main` 上驗證清單，不套用：

| Job | 內容 |
|-----|------|
| `validate` | `ci/scripts/validate-kustomize.sh`（建置每個 build root、輸出 `rendered/`）、`ci/scripts/run-deploy-gates.sh`（部署門禁與各守門 `--selftest`）、抽出 PrometheusRule |
| `kubeconform` | `rendered/` 對 vendored schema 的嚴格驗證 |
| `kube-linter` | `rendered/`，設定在 `.kube-linter.yaml` |
| `promtool-rules` | `promtool check rules` 與 `tests/prometheus-rules/*.test.yaml` |

## 前提

| 工具 | 用途 |
|------|------|
| kubectl | `kubectl kustomize` 本機渲染；叢集存取 |
| kubeconform、kube-linter、promtool | 對應的 CI 檢查（promtool 可選） |
| python3 + pyyaml | 部署門禁 |
| sops、age、kubeseal | 管理 `.sops.yaml` 定義的加密來源檔、封裝 SealedSecret |

## 依賴程式碼庫的檔案

| 本庫 | 依賴 | 取得方式 |
|------|------|----------|
| `ci/scripts/check-app-deploy-contract.py`、`check-workload-connection-labels.py` | 應用契約（程式碼庫從程式推導） | 取自 overlay `images:` 所引用映像的 OCI label `tw.gov.chepb.deploy-contract`；label 上線前只跑 `--selftest`，`CHEPB_APP_CONTRACT` 可指向本機的契約檔手動實檢 |
| `clusters/**`、`components/git-source` | Argo CD 的 `repoURL`／`path` 指向程式碼庫 `infra/k8s/...` | 叢集切換到本庫時改 |
| `ci/release/*.sh` | 在程式碼庫的 pipeline 內執行（`$CI_PROJECT_DIR`、`deploy/<env>` tag） | 尚未在本庫使用 |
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
