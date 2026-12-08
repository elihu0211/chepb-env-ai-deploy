# AGENTS.md

Vendor-neutral instructions for coding agents. This file is canonical; `CLAUDE.md` only imports it (`@AGENTS.md`).

chepb（環境知識庫／法規諮詢平台）的 Kubernetes 部署清單。目錄、前提與部署現況見 [`README.md`](README.md)。

## 職責邊界

- **本庫**：chepb 租戶的清單——應用工作負載（`apps/`）、租戶自管的資料層與網路（`infrastructure/`）、本庫在各叢集的 Argo CD 物件（`clusters/`），以及驗證它們的門禁（`ci/`、`tests/`）。
- **不在本庫**：
  - 應用程式碼、映像建置：程式碼庫 [`KMENV/chepb-env-ai`](https://github.com/KMENV/chepb-env-ai)（映像在 `ghcr.io/kmenv/chepb-env-ai/*`）。
  - 叢集範圍的共用物件（Argo CD 本身、CNI、Gateway、cert-manager、CNPG operator、監控堆疊、平台告警）：`cluster-deploy`。
- **契約方向**：應用側的事實（上傳上限、測試用 Postgres 映像、metrics、必要設定鍵）只經應用契約取得，契約隨映像發布（OCI label `tw.gov.chepb.deploy-contract`），門禁讀 overlay `images:` 所引用的那張映像。`_app_contract.CONTRACT_OVERLAYS` 列出的 app overlay 各驗它自己引用的那張 backend 映像（`ci/scripts/_app_contract.py`）。門禁不讀程式碼庫的檔案，也不讀程式碼庫 `main`（與上線的映像版本錯位）；映像沒有 label 就紅。

## 目錄

| 路徑 | 內容 |
|------|------|
| `apps/{base,components,overlays}/` | 應用層 Kustomize：`base/<unit>/` 一個部署單元一個目錄、與環境無關；`components/` 可選功能；`overlays/<env>/` 一個環境一個 overlay（`overlays/<env>/langfuse/` 是該區 Langfuse 的 infra prereqs） |
| `infrastructure/{base,overlays}/` | 租戶自管的平台層：PostgreSQL（CNPG Cluster）、Valkey、SeaweedFS、namespace、RBAC、NetworkPolicy |
| `clusters/{base,staging,prod}/` | Argo CD 物件：`base/` 兩個環境共用，環境目錄只放該環境的差異 |
| `components/` | 跨層共用的 Kustomize Component（對外網域、git source URL） |
| `capacity/` | 叢集容量 profile（ResourceQuota 的唯一真相） |
| `ci/scripts/`、`ci/security/`、`ci/schemas/` | 部署門禁、trivy 設定豁免政策（`ci/security/trivy-ignore.rego`）與 kubeconform 用的 vendored schema；路徑常數只在 `ci/scripts/_paths.py` |
| `.github/workflows/` | CI（`ci`）、每週映像稽核（`audit`）、prod 晉升與回退（`promote-prod`、`rollback-prod`）；倉庫設定見 [`docs/github-settings.md`](docs/github-settings.md) |
| `ci/release/` | 上述 workflow 呼叫的發布腳本：prod 晉升與回退 |
| `tests/prometheus-rules/` | PrometheusRule 的 promtool 單元測試 |
| `scripts/ops/`、`scripts/keycloak-bootstrap/` | 叢集操作腳本、Keycloak 管理 client 與初始管理員的冪等建立 |

- **base 不帶環境名**：環境差異（namespace、priorityClass、SealedSecret、對外路由、容量）只放 `overlays/<env>/`，用 patch 改 base，不複製一份 base。
- **Image tag** 只寫在 `apps/overlays/<env>/kustomization.yaml` 的 `images:`。prod 的 `images:` 只由 `promote-prod` 從 staging 解析成 digest 寫入，不手改（[`docs/promote-prod.md`](docs/promote-prod.md)）。
- **prod 追 `prod/v*` tag**：prod 的 `chepb-root` 與工作負載都追最高版本的 `prod/vX.Y.Z`，`main` 上的任何改動（含共用的 base、`clusters/prod`）要等下一次晉升才進 prod。`prod/*` tag 只由 `promote-prod`／`rollback-prod` 建立，不移動、不刪除。
- **新增 build root**（Argo CD 直接同步的目錄）要讓 `validate-kustomize.sh` 探索得到：放在 `<層>/overlays/<env>/`、`clusters/<env>/`，或由 `clusters/*/application-*.yaml` 的 `path` 指到。
- 命名依共用 skill `name-files`；增改 `docs/` 前用 `structure-docs`。

## Commands

從本庫根執行：

```bash
kubectl kustomize apps/overlays/staging            # 渲染單一 overlay
bash ci/scripts/validate-kustomize.sh              # 建置全部 build root
bash ci/scripts/run-deploy-gates.sh                # 部署門禁（含各守門 --selftest；讀映像 label 需要 GHCR_TOKEN，或 gh auth refresh -s read:packages 後的 gh）
RENDER_OUT=rendered bash ci/scripts/validate-kustomize.sh && sh ci/scripts/run-kubeconform.sh rendered/
kube-linter lint --config .kube-linter.yaml rendered/
trivy config --severity CRITICAL,HIGH --exit-code 1 --ignore-policy ci/security/trivy-ignore.rego rendered/
uv run --no-project --with pyyaml sh tests/prometheus-rules/run.sh   # 需要 promtool
```

## Conventions

- **清單先行**：程式碼與清單要一起改時，先合併本庫向後相容的清單（新映像還沒上線也能跑），再合併程式碼庫；清單拿掉舊行為要等新映像已在兩區上線。
- **叢集只由 Argo CD 依 git 同步**：不手改 live 資源，不對整棵樹遞迴 `kubectl apply`；叢集操作指令（`kubectl`、`helm`、`argocd`）只放 `scripts/ops/`。
- **staging 追本庫 `main`，prod 追 `prod/v*` tag**：`clusters/prod/` 與共用 base 的改動要等下一次晉升才進 prod。staging 的映像 tag 由 Image Updater commit 進 `main`，不要手改 `apps/overlays/staging` 的 `images:` 去追新映像。
- **手動一次性 Job**：沒有 owner 的 Job 自帶 `ttlSecondsAfterFinished` 與 `activeDeadlineSeconds` 上限，配套 ConfigMap 的 `ownerReferences` 指向該 Job；`--from=cronjob` 原樣建的 Job 不加 TTL（[`docs/one-off-jobs.md`](docs/one-off-jobs.md)）。
- **機密一律封印**：Secret 以 SealedSecret 進版控；明文來源以 SOPS 加密（`.sops.yaml`），編輯後在本機用 `scripts/ops/reseal-secrets.sh <env>` 重新封裝（CI 不封裝），來源與封裝結果同一個 PR。不提交明文。
- **CI 只用一個 secret：`GHCR_TOKEN`**。不加 GitHub App、PAT 或其他 secret；需要寫入的 job 用內建 `GITHUB_TOKEN`（job 內 `permissions: contents: write`）。`main` 不設「必須經 PR」或「必要檢查」：晉升與 Image Updater 都直接推 `main`（[`docs/decisions.md`](docs/decisions.md) D22）。
- **容量**：只改 `capacity/<cluster>.yaml`，ResourceQuota 的 `hard` 由 `check-*-quota-headroom.py --write` 寫回，見 [`capacity/README.md`](capacity/README.md)。
- 升級含 CRD 的 Helm chart 時，先更新 CRD，再升級 operator。
- **chart 升版 PR 的綠燈要有意義**：Application 的 `chart:` 來源由叢集上的 repo-server 渲染，kustomize 門禁看不到；`check-helm-chart-render.py` 在 PR 階段用同一份 values `helm template`，渲染失敗（缺 CRD、values 結構改版）就擋下。資料層與狀態型 chart 的大版本仍須人工合併，並先在 staging 驗證（`renovate.jsonc`）。
- **第三方映像與 Helm chart 版本由 Renovate 追蹤**（`renovate.jsonc`，由倉庫上的 Renovate GitHub App 執行；本庫 workflow 的 GitHub Actions 一併追蹤並釘 commit SHA）。專案自建映像、LiteLLM（只釘 digest）與 `bitnamilegacy` 刻意排除；CNPG PostGIS 映像（`ImageCatalog`）與 Database 的 postgis `version` 同一組 PR 更新，要等應用契約換成同一張映像才會綠；CNPG `imageName`（Langfuse）、CI 工具映像（`ci/tool-images.env`）不在追蹤範圍。Renovate 合併進 `main` 的改動同樣要等下一次晉升才進 prod。

## Safety

- 合併進 `main` 會由 Argo CD 同步到叢集（`prune: true` 會刪資源）；刪資源、改 CNPG `Cluster`、改 `clusters/` 前先問。
- `clusters/` 的 `chepb-root` 用 `default` project（見 `clusters/base/application-chepb-root.yaml` 註解）；不要把它改成 `chepb`。`default` 的資源種類白名單以 `cluster-deploy` 的 `manifests/base/argocd/self/appproject-default.yaml` 為準，本庫門禁看不到；在 `clusters/<env>/` 新增白名單外的種類前，先在 `cluster-deploy` 放行並確認 live 生效，否則 `chepb-root` 整批 sync 會被拒絕。

## Done when

- `validate-kustomize.sh` 與 `run-deploy-gates.sh` 全綠，PR 的 `ci-ok`（匯總 `validate`：建置、門禁、kubeconform、kube-linter、trivy config、promtool；動到 `renovate.jsonc` 時加 `renovate-config`）全綠。
- 只搬動或重構、不打算改變叢集狀態時：改動前後各 build root 的 `kubectl kustomize` 輸出逐位元組相同（`RENDER_OUT=… bash ci/scripts/validate-kustomize.sh` 兩次後 `diff -r`）。
