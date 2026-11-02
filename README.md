# Infra

Kubernetes 部署組態，以 GitOps 管理：宣告式設定存放於 git，由 Argo CD 同步至叢集。

[← 專案首頁](../README.md)

## 目錄結構

| 路徑 | 內容 |
|------|------|
| `k8s/apps/` | 應用工作負載（Backend、Frontend、Keycloak、LiteLLM、Embedding、Parse Worker 等），Kustomize base／components／overlays |
| `k8s/infrastructure/` | 本倉自管的平台元件：資料儲存、網路、Gateway、儲存類別等；叢集共用的監控堆疊與平台告警由 `cluster-deploy` 倉部署，不在此 |
| `k8s/argocd/` | Argo CD bootstrap、Application、ApplicationSet、AppProject |
| `k8s/argocd-clusters/` | 各叢集專屬 overlay，決定該叢集要同步哪些環境 |
| `k8s/components/` | 跨層共用的 Kustomize Component |
| `k8s/sealed-secrets/` | Vendored Sealed Secrets Helm chart（上游 chart 文件見 `chart/README.md`） |
| `k8s/capacity/` | 叢集容量 profile，見 [k8s/capacity/README.md](k8s/capacity/README.md) |
| `k8s/schemas/` | kubeconform 使用的 vendored schema，見 [k8s/schemas/README.md](k8s/schemas/README.md) |
| `keycloak-bootstrap/` | Keycloak 管理 client 與初始管理員的冪等建立腳本，見 [keycloak-bootstrap/README.md](keycloak-bootstrap/README.md) |
| `hosts/k8s-node/` | k3s 節點主機層設定（不屬 GitOps），見 [hosts/k8s-node/README.md](hosts/k8s-node/README.md) |
| `hosts/ci-runner/` | CI runner 主機層設定（不屬 GitOps），見 [hosts/ci-runner/README.md](hosts/ci-runner/README.md) |
| `prometheus-rule-tests/` | Prometheus 告警規則的單元測試，以 `run.sh` 執行 |
| `delivery/release/` | 發布腳本：移動 `deploy/<env>` tag、更新 overlay 映像 tag、prod 晉升 MR |
| `delivery/scripts/` | 驗證部署清單的 CI／hook 腳本（容量與配額、NetworkPolicy、Argo CD 等門禁），隨 `infra/` 走；路徑常數集中在 `_paths.py`。驗證應用程式的腳本留在 `scripts/ci/`，應用側不得讀 `infra/` |

`apps/` 與 `infrastructure/` 的分界：應用層放業務相關的 Deployment、Service、ConfigMap、Job、CronJob；資料儲存（PostgreSQL、Valkey、SeaweedFS）、網路、Gateway 與儲存類別屬平台層，不放進 `apps/`。應用自己的告警規則（`k8s/apps/base/alerts/`）屬應用層，隨 `deploy/<env>` tag 發布；叢集共用的監控堆疊與平台告警在 `cluster-deploy` 倉。

## Kustomize 結構

```
apps/
├── base/<service>/   單一服務的通用資源，與環境無關
├── components/       可選功能模組（kind: Component），由 overlay 按需引用
└── overlays/<env>/   一個環境一個 overlay：namespace、image tag 與環境差異的 patch
```

- 所有 overlay 直接繼承 `base/<service>/`，不做 base 疊加。
- Image tag 只寫在 `overlays/<env>/kustomization.yaml` 的 `images:` 區塊，由 CI 更新；`base/` 不含環境特定的 tag。
- Image tag 為 content-addressed（含內容雜湊），僅在自身內容變動時才產生新 tag。
- ConfigMap 由 `configMapGenerator` 從單一來源產生，不維護重複副本。

## 部署流程

```
main 合併
  → CI 建置映像（content-addressed tag）並掃描（container-scan）
  → update-infra-staging（自動）  寫入 staging 的 image tag → 移動 deploy/staging tag
  → update-infra-prod（手動）     經 MR 寫入 prod 的 image tag → 移動 deploy/prod tag
  → Argo CD 偵測 tag 移動，同步對應環境
```

應用層的 Argo CD Application 追蹤的是 `deploy/<env>` **tag**，而非 `main`。tag 指向的 commit 同時包含該次 pipeline 來源 commit 的 manifest 與同一條 pipeline 建出的映像 tag，由 `infra/delivery/release/publish-env-tag.sh` 移動，因此 manifest 與映像一定同步上線：

- 應用 overlay 的變更在 `main` 合併後不會立即生效，須等 pipeline 走到對應的 `update-infra-*` job。
- 追溯某次部署的來源：查看 `deploy/<env>` tag 所指 commit 的 `Source-Commit`／`Pipeline-Id` trailer。
- 不手動移動 `deploy/*` tag，下一次發布會將其移走。
- 平台層與 Argo CD 自身的 Application 與映像無關，追蹤 `main`。

Base image（模型、後端依賴）以獨立的低頻 pipeline（[`.gitlab-ci.base-images.yml`](../.gitlab-ci.base-images.yml)）建置，產出的 digest 以 `IMG_*` 變數釘選於 [`.gitlab-ci.yml`](../.gitlab-ci.yml)；App pipeline 會先驗證釘選的 base image 存在。

## 前置工具

| 工具 | 用途 |
|------|------|
| kubectl | 叢集存取；`kubectl kustomize` 供本機渲染 manifest |
| kubeconform | Manifest schema 驗證（pre-push 使用） |
| sops、age | 管理 `.sops.yaml` 定義的加密設定檔 |
| kubeseal | SealedSecret 封裝 |
| promtool | Prometheus 規則檢查（可選） |

未安裝 promtool 時對應的 hook 會略過，CI 仍會執行檢查。

## 本機驗證

```bash
kubectl kustomize infra/k8s/apps/overlays/<env>   # 渲染單一 overlay
bash infra/delivery/scripts/validate-kustomize.sh             # 驗證全部 overlay
uv run --no-project --with pyyaml sh infra/prometheus-rule-tests/run.sh   # 告警規則檢查與測試（需 promtool）
```

## Secrets

Secret 以 SealedSecret 形式納入版控；明文來源以 SOPS 加密，人只編輯加密來源檔，再由腳本重新封裝：

```bash
sops <加密來源檔>
bash scripts/ops/reseal-secrets.sh <env>
```

提交後由 Argo CD 套用。不將明文 Secret 提交進版控。

## 慣例

- 變更一律經 MR 合併；叢集狀態只由 Argo CD 依 git 同步，不手動修改 live 資源。
- 不對整個 `k8s/` 目錄遞迴 `kubectl apply`。
- 升級含 CRD 的 Helm chart 時，先更新對應的 CRD，再升級 operator。
- 叢集操作指令（`kubectl`、`helm`、`argocd`）只允許出現在 `scripts/ops/`，由 CI 守門檢查。
