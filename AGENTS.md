# AGENTS.md

Vendor-neutral instructions for coding agents. This file is canonical; `CLAUDE.md` only imports it (`@AGENTS.md`).

chepb（環境知識庫／法規諮詢平台）的 Kubernetes 部署清單。目錄、前提與部署現況見 [`README.md`](README.md)。

## 職責邊界

- **本庫**：chepb 租戶的清單——應用工作負載（`apps/`）、租戶自管的資料層與網路（`infrastructure/`）、本庫在各叢集的 Argo CD 物件（`clusters/`），以及驗證它們的門禁（`ci/`、`tests/`）。
- **不在本庫**：
  - 應用程式碼、映像建置：程式碼庫 [`thuaisse-lab/chepb-1150011621`](https://gitlab.com/thuaisse-lab/chepb-1150011621)。
  - 叢集範圍的共用物件（Argo CD 本身、CNI、Gateway、cert-manager、CNPG operator、監控堆疊、平台告警）：`thuaisse-lab/cluster-deploy`。
- **契約方向**：應用側的事實（上傳上限、測試用 Postgres 映像、metrics、必要設定鍵）只經應用契約取得，契約隨映像發布（OCI label `tw.gov.chepb.deploy-contract`），門禁讀 overlay `images:` 所引用的那張映像。門禁不讀程式碼庫的檔案，也不讀程式碼庫 `main`（與上線的映像版本錯位）。讀契約的兩支守門（`check-app-deploy-contract.py`、`check-workload-connection-labels.py`）在 label 上線前只跑 `--selftest`。

## 目錄

| 路徑 | 內容 |
|------|------|
| `apps/{base,components,overlays}/` | 應用層 Kustomize：`base/<unit>/` 一個部署單元一個目錄、與環境無關；`components/` 可選功能；`overlays/<env>/` 一個環境一個 overlay（`overlays/<env>/langfuse/` 是該區 Langfuse 的 infra prereqs） |
| `infrastructure/{base,overlays}/` | 租戶自管的平台層：PostgreSQL（CNPG Cluster）、Valkey、SeaweedFS、namespace、RBAC、NetworkPolicy、StorageClass |
| `clusters/{base,staging-server,twcc}/` | Argo CD 物件：`base/` 兩站共用，站台目錄只放該站的差異 |
| `components/` | 跨層共用的 Kustomize Component（對外網域、git source URL） |
| `capacity/` | 叢集容量 profile（ResourceQuota 的唯一真相） |
| `ci/scripts/`、`ci/schemas/` | 部署門禁與 kubeconform 用的 vendored schema；路徑常數只在 `ci/scripts/_paths.py` |
| `ci/release/` | 發布腳本（映像 tag 寫回、環境 tag、prod 晉升）；本庫 CI 不呼叫 |
| `tests/prometheus-rules/` | PrometheusRule 的 promtool 單元測試 |
| `scripts/ops/`、`scripts/keycloak-bootstrap/` | 叢集操作腳本、Keycloak 管理 client 與初始管理員的冪等建立 |
| `hosts/` | 節點與 CI runner 的主機層設定（不屬 GitOps） |
| `vendor/sealed-secrets-chart/` | Vendored Sealed Secrets controller chart |

- **base 不帶環境名**：環境差異（namespace、priorityClass、SealedSecret、對外路由、容量）只放 `overlays/<env>/`，用 patch 改 base，不複製一份 base。
- **Image tag** 只寫在 `apps/overlays/<env>/kustomization.yaml` 的 `images:`。
- **新增 build root**（Argo CD 直接同步的目錄）要讓 `validate-kustomize.sh` 探索得到：放在 `<層>/overlays/<env>/`、`clusters/<站>/`，或由 `clusters/*/application-*.yaml` 的 `path` 指到。
- 命名依共用 skill `name-files`；增改 `docs/` 前用 `structure-docs`。

## Commands

從本庫根執行：

```bash
kubectl kustomize apps/overlays/staging            # 渲染單一 overlay
bash ci/scripts/validate-kustomize.sh              # 建置全部 build root
bash ci/scripts/run-deploy-gates.sh                # 部署門禁（含各守門 --selftest）
RENDER_OUT=rendered bash ci/scripts/validate-kustomize.sh && sh ci/scripts/run-kubeconform.sh rendered/
kube-linter lint --config .kube-linter.yaml rendered/
uv run --no-project --with pyyaml sh tests/prometheus-rules/run.sh   # 需要 promtool
python3 ci/scripts/compare-legacy-render.py <程式碼庫 clone>          # 與程式碼庫 infra/k8s 逐位元組比對渲染
```

## Conventions

- **清單先行**：程式碼與清單要一起改時，先合併本庫向後相容的清單（新映像還沒上線也能跑），再合併程式碼庫；清單拿掉舊行為要等新映像已在兩區上線。
- **叢集只由 Argo CD 依 git 同步**：不手改 live 資源，不對整棵樹遞迴 `kubectl apply`；叢集操作指令（`kubectl`、`helm`、`argocd`）只放 `scripts/ops/`。
- **Argo CD 的 `repoURL`／`path` 目前指向程式碼庫的 `infra/k8s/...`**（叢集尚未切換到本庫）。改 `clusters/` 時不要動這兩個欄位；門禁靠 `ci/scripts/_paths.py` 的 `LEGACY_SOURCE_PATHS` 換成本庫路徑，切換時整張表一併刪除。
- **機密一律封印**：Secret 以 SealedSecret 進版控；明文來源以 SOPS 加密（`.sops.yaml`），編輯後用 `scripts/ops/reseal-secrets.sh <env>` 重新封裝。不提交明文。
- **容量**：只改 `capacity/<cluster>.yaml`，ResourceQuota 的 `hard` 由 `check-*-quota-headroom.py --write` 寫回，見 [`capacity/README.md`](capacity/README.md)。
- 升級含 CRD 的 Helm chart 時，先更新 CRD，再升級 operator。

## Safety

- 合併進 `main` 會由 Argo CD 同步到叢集（`prune: true` 會刪資源）；刪資源、改 CNPG `Cluster`、改 `clusters/` 前先問。
- `clusters/` 的 `chepb-root` 用 `default` project（見 `clusters/base/application-chepb-root.yaml` 註解）；不要把它改成 `chepb`。

## Done when

- `validate-kustomize.sh` 與 `run-deploy-gates.sh` 全綠，MR pipeline（`validate`、`kubeconform`、`kube-linter`、`promtool-rules`）全綠。
- 只搬動或重構、不打算改變叢集狀態時：`compare-legacy-render.py` 零差異。
