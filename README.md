# chepb-deploy

chepb 的 Kubernetes 部署清單，以 GitOps 管理：宣告式設定存放於 git，由 Argo CD 同步至叢集。規則見 [`AGENTS.md`](AGENTS.md)。

## 現況：staging 追本庫，prod 尚未切換

- staging（叢集 staging-server）的 Argo CD 從本庫 `main` 同步（`clusters/staging-server/`），新映像由 Argo CD Image Updater 寫回 overlay。
- prod（叢集 TWCC）仍從程式碼庫 [`thuaisse-lab/chepb-1150011621`](https://gitlab.com/thuaisse-lab/chepb-1150011621) 的 `infra/k8s/argocd-clusters/twcc` 同步；本庫的 `clusters/prod/` 已指向本庫，切換時才生效。切換前以 `python3 ci/scripts/compare-legacy-render.py <程式碼庫 clone>` 確認 prod 的清單與程式碼庫相同（`clusters/` 的 repoURL、path、targetRevision 為預期差異）。

本庫與程式碼庫 `infra/` 的目錄對應：

| 本庫 | 程式碼庫 `infra/` |
|------|-------------------|
| `apps/` | `k8s/apps/`（`apps/base/langfuse-prod` 改為 `apps/overlays/prod/langfuse`，staging 那份為 `apps/overlays/staging/langfuse`） |
| `infrastructure/` | `k8s/infrastructure/`（`overlays/prod/infra/` 已攤平進 `overlays/prod/`） |
| `clusters/base/`、`clusters/staging-server/`、`clusters/prod/` | `k8s/argocd/`、`k8s/argocd-clusters/staging-server/`、`k8s/argocd-clusters/twcc/` |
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
| `ci/release/` | 本庫 CI 的發布腳本：兩區機密重新封裝、prod 晉升 |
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
  → staging：Argo CD Image Updater 偵測新 tag，把 apps/overlays/staging 的 images: commit 進本庫 main
    → Argo CD 依本庫 main 同步 staging
  → prod（驗收、晉升時由人按 promote-prod）：映像釘 digest → 契約實檢與掃描 → 映像 MR 自動合併
    → 建 prod/vX.Y.Z → Argo CD 追最高的 prod/v* tag 同步 prod
```

- staging 追本庫 `main`；prod（`chepb-root` 與工作負載）追最高版本的 `prod/v*` tag，`main` 上的清單改動要等晉升才進 prod。清單變更走 MR。
- 追溯某次部署：staging 看本庫 `main` 的 commit（Image Updater 的 commit 訊息列出映像與 tag）；prod 看 GitLab Environments 的 `production` 與 `prod/v*` tag 的訊息。
- 晉升、回退、dry-run見 [`docs/promote-prod.md`](docs/promote-prod.md)，理由見 [`docs/decisions.md`](docs/decisions.md)。
- Image Updater 的設定、tag 規則與限制見 [`clusters/staging-server/image-updater.yaml`](clusters/staging-server/image-updater.yaml)；憑證見 [`docs/argocd-repository.md`](docs/argocd-repository.md)。
- prod 切換前仍追程式碼庫的 `deploy/prod` tag。

## CI

`.gitlab-ci.yml` 在 MR 與 `main` 上驗證清單，不套用：

| Job | 內容 |
|-----|------|
| `validate` | `ci/scripts/validate-kustomize.sh`（建置每個 build root、輸出 `rendered/`）、`ci/scripts/run-deploy-gates.sh`（部署門禁與各守門 `--selftest`）、抽出 PrometheusRule |
| `kubeconform` | `rendered/` 對 vendored schema 的嚴格驗證 |
| `kube-linter` | `rendered/`，設定在 `.kube-linter.yaml` |
| `promtool-rules` | `promtool check rules` 與 `tests/prometheus-rules/*.test.yaml` |
| `reseal-staging-secret`、`reseal-prod-secret` | `main` 上 `apps/overlays/<env>/sealed-secrets/.env.<env>.enc` 變更時重新封裝該區的 SealedSecret 並 commit 回 `main`（`ci/release/reseal-app-secret-commit.sh`）。需要 protected+masked 變數 `SOPS_AGE_KEY`、prod 另需 file 變數 `SEALED_SECRETS_CERT_PROD`（[`docs/reseal-prod-secret.md`](docs/reseal-prod-secret.md)），以及專案設定 CI/CD → Job token permissions 的 Allow Git push requests to the repository |
| `promote-prod`、`promote-prod-dry-run`、`rollback-prod` | `main` pipeline 上的手動 job（environment `production`）：晉升（staging 映像釘 digest、契約實檢、container scan、映像 MR 自動合併、建 `prod/vX.Y.Z`）、dry-run、回退（[`docs/promote-prod.md`](docs/promote-prod.md)） |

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
| `ci/release/scan-promotion-images.sh` | 程式碼庫 `scripts/ci/run-container-scan.sh` 的掃描門檻；掃描豁免 `.trivyignore`、`security/vex/chepb.openvex.json` | 門檻照抄，改動要兩邊一起改；豁免檔由 `prepare-prod-promotion.sh` 以 `CI_JOB_TOKEN` 從程式碼庫 `main` 取得 |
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
