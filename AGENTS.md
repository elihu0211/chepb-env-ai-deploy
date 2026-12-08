# AGENTS.md

chepb 的 Kubernetes 部署清單（GitOps）。系統全貌、目錄與上線流程見 [`README.md`](README.md)；本檔只放改動時必須遵守、從檔案看不出來的規則。

## 依任務再讀

| 要做的事 | 先讀 |
|----------|------|
| 晉升、回退、hotfix、smoke test | [`docs/promote-prod.md`](docs/promote-prod.md) |
| 改 `clusters/`、git 來源、Argo CD 憑證 | [`clusters/README.md`](clusters/README.md)、[`docs/argocd-repository.md`](docs/argocd-repository.md) |
| 改 AppProject | [`clusters/base/README.md`](clusters/base/README.md) |
| 改資源 requests、配額、PVC | [`capacity/README.md`](capacity/README.md) |
| 改 workflow、secret、倉庫設定 | [`docs/github-settings.md`](docs/github-settings.md) |
| 改機密 | [`docs/reseal-prod-secret.md`](docs/reseal-prod-secret.md) |
| 寫手動 Job 或維運腳本 | [`docs/one-off-jobs.md`](docs/one-off-jobs.md) |
| 動 PostgreSQL 備份或還原 | [`docs/restore-postgres.md`](docs/restore-postgres.md) |
| kubeconform 缺 schema | [`ci/schemas/README.md`](ci/schemas/README.md) |
| 想改掉某個看似奇怪的設計 | [`docs/decisions.md`](docs/decisions.md)（索引在 [`docs/README.md`](docs/README.md#決策主題)） |

## 職責邊界

| 內容 | 位置 |
|------|------|
| chepb 租戶清單、Argo CD 物件、驗證清單的門禁 | 本庫 |
| 應用程式碼、映像建置 | [`KMENV/chepb-env-ai`](https://github.com/KMENV/chepb-env-ai)，映像在 `ghcr.io/kmenv/chepb-env-ai/*` |
| Argo CD、CNI、Gateway、cert-manager、CNPG operator、監控堆疊、平台告警 | `cluster-deploy` |

**應用契約是唯一的跨庫輸入**：上傳上限、Postgres 映像、metrics、必要設定鍵等應用事實，由 overlay `images:` 引用的 backend 映像以 OCI label 提供（`ci/scripts/_app_contract.py`）。門禁讀那張映像，不讀程式碼庫的檔案；映像缺 label 即失敗。

## 變更流程

```mermaid
---
config:
  look: neo
---
flowchart LR
    wt["分支／worktree"] --> local["本機：build 與部署門禁"] --> pr["PR"] --> ci["ci-ok"] --> merge["squash 合併"] --> stg["staging 同步"] --> prod["下次晉升才進 prod"]
```

- PR 加 `automerge` 標籤，`ci-ok` 通過後自動合併；改 `.github/workflows/` 的 PR 不加，由人合併。
- **清單先行**：程式與清單要一起改時，先合併向後相容的清單，再合併程式碼庫；移除舊行為要等兩區都已上線新映像。
- 文件與它描述的清單、腳本在同一個 PR 更新。

## 不變式

| 規則 | 原因 |
|------|------|
| base 不帶環境名；環境差異用 overlay patch，不複製 base | 兩區共用同一份定義 |
| `overlays/staging` 的 `images:` 由 Image Updater 寫，`overlays/prod` 的由 `promote-prod` 寫 | 手改會被覆蓋或破壞 digest 釘選 |
| `prod/*` tag 只增加，不移動、不刪除 | prod 追最高版本；回退靠更高版號 |
| prod 的任何改動（含 base、`clusters/prod`）經晉升生效 | prod 追 tag，不追 `main` |
| CI 只用 `GHCR_TOKEN` 與內建 `GITHUB_TOKEN` | [D22](docs/decisions.md) |
| `main` 不設「必須經 PR」或「必要檢查」 | 晉升與 Image Updater 直接推 `main` |
| 叢集只由 Argo CD 依 git 同步；`kubectl`、`helm`、`argocd` 指令放 `scripts/` 與操作指南 | 避免 live 與 git 分岔 |
| 要讓別的控制器管某欄位，就不在清單宣告它 | server-side apply 的欄位擁有權（[D7](docs/decisions.md)） |
| Secret 只以 SealedSecret 進版控；加密來源與封裝結果同一個 PR | 沒有守門比對兩者是否一致 |
| ResourceQuota 的 `hard` 由 `check-*-quota-headroom.py --write` 產生 | 容量只有一個來源 |
| 沒有 owner 的 Job 帶 TTL 與 `activeDeadlineSeconds` | 完成的 Job 會釘住映像與 quota |
| 本庫是公開倉庫 | 文件、清單、log 與 artifact 不放明文機密與內部位址 |

## 放置與命名

- 新的 build root 要讓 `validate-kustomize.sh` 探索得到：`<層>/overlays/<env>/`、`clusters/<env>/`，或由 `clusters/*/application-*.yaml` 的 `path` 指到。
- 命名依共用 skill `name-files`；增改 `docs/` 前用 `structure-docs`。
- 決策紀錄只增不改：新增一筆，舊的只更新狀態行。
- 版本、數量、清單這類會變動的值指向來源檔，不抄進文件。
- 圖用 Mermaid，不寫死主題與填色。
- 升級含 CRD 的 Helm chart：先更新 CRD，再升 operator。
- 第三方映像、chart 與 Actions 版本由 [`renovate.jsonc`](renovate.jsonc) 管理，排除範圍與人工合併清單寫在該檔。

## Commands

從本庫根執行：

```bash
kubectl kustomize apps/overlays/staging
```

```bash
bash ci/scripts/validate-kustomize.sh
```

```bash
bash ci/scripts/run-deploy-gates.sh
```

```bash
RENDER_OUT=rendered bash ci/scripts/validate-kustomize.sh && sh ci/scripts/run-kubeconform.sh rendered/
```

```bash
kube-linter lint --config .kube-linter.yaml rendered/
```

```bash
trivy config --severity CRITICAL,HIGH --exit-code 1 --ignore-policy ci/security/trivy-ignore.rego rendered/
```

```bash
uv run --no-project --with pyyaml sh tests/prometheus-rules/run.sh
```

`run-deploy-gates.sh` 讀映像 label 需要 `GHCR_TOKEN`，或已執行 `gh auth refresh -s read:packages` 的 `gh`。最後一行需要 `promtool`。

## Safety

先取得使用者同意：

| 動作 | 風險 |
|------|------|
| 刪除清單中的資源 | Argo CD `prune: true` 會刪掉 live 資源 |
| 改 CNPG `Cluster`、`ObjectStore`、PVC | 資料中斷或遺失 |
| 改 `clusters/` | 影響整組 Application |
| 執行 `promote-prod`、`rollback-prod`、推 `prod/*` tag | prod 立即換版 |

`chepb-root` 維持 `default` project（原因寫在 `clusters/base/application-chepb-root.yaml`）。`default` 允許的來源與資源種類由 `cluster-deploy` 管理，本庫門禁看不到：在 `clusters/<env>/` 新增未放行的種類前，先在平台庫放行並確認生效，否則 `chepb-root` 整批同步被拒。

## Done when

- `validate-kustomize.sh`、`run-deploy-gates.sh` 全過，PR 的 `ci-ok` 通過。
- 只搬動或重構時：改動前後各 build root 的渲染結果逐位元組相同（`RENDER_OUT` 各跑一次後 `diff -r`）。
