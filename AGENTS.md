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
| 建立手動 Job、寫維運腳本 | [`docs/one-off-jobs.md`](docs/one-off-jobs.md) |
| 動 PostgreSQL 備份或還原 | [`docs/restore-postgres.md`](docs/restore-postgres.md) |
| kubeconform 缺 schema | [`ci/schemas/README.md`](ci/schemas/README.md) |
| 想改掉某個看似奇怪的設計 | [`docs/decisions.md`](docs/decisions.md)（索引在 [`docs/README.md`](docs/README.md#決策主題)） |

## 職責邊界

- 應用程式碼與映像建置在 [`KMENV/chepb-env-ai`](https://github.com/KMENV/chepb-env-ai)；叢集共用元件與節點設定在平台庫 `cluster-deploy`。
- 門禁需要的應用事實（上傳上限、Postgres 映像、metrics、必要設定鍵等）只從 overlay `images:` 引用的 backend 映像 OCI label 取得（`ci/scripts/_app_contract.py`），不讀程式碼庫的檔案；缺 label 即失敗。例外是 migration 清單，讀映像裡的檔案（[D40](docs/decisions.md)）。

## 變更流程

- 合併進 `main`，staging 立即同步；prod 等下一次晉升。
- 合併靠 PR 的 `automerge` 標籤（`ci-ok` 通過後 squash）；`main` 沒有必要檢查，原生 auto-merge（`gh pr merge --auto`）不等 CI。開 PR 當下就帶標籤（`gh pr create --label automerge`）：workflow 讀的是事件發生時的標籤，晚加的標籤要再推一個 commit 才會觸發合併。改 `.github/workflows/` 的 PR 不加標籤，由人合併。
- **清單先行**：程式與清單要一起改時，先合併向後相容的清單，再合併程式碼庫；移除舊行為要等兩區都已上線新映像。
- 文件與它描述的清單、腳本在同一個 PR 更新。

## 不變式

| 規則 | 原因 |
|------|------|
| base 不帶環境名；環境差異用 overlay patch，不複製 base | 兩區共用同一份定義 |
| `overlays/staging` 的 `images:` 由 Image Updater 寫，`overlays/prod` 的由 `promote-prod` 寫 | 手改會被覆蓋或破壞 digest 釘選 |
| `prod/*` tag 只增加，不移動、不刪除 | prod 追最高版本；回退靠更高版號 |
| 正式區 overlay 的 `MIGRATIONS_ALLOW_NEWER_DATABASE` 不改名、不移除 | 回退前以它判斷目標版本能不能接上較新的資料庫（[D40](docs/decisions.md)） |
| prod 的任何改動（含 base、`clusters/prod`）經晉升生效 | prod 追 tag，不追 `main` |
| CI 只用 `GHCR_TOKEN` 與內建 `GITHUB_TOKEN` | [D22](docs/decisions.md) |
| `main` 不設「必須經 PR」或「必要檢查」 | 晉升與 Image Updater 直接推 `main` |
| 叢集只由 Argo CD 依 git 同步；`kubectl`、`helm`、`argocd` 指令放 `scripts/` 與操作指南 | 避免 live 與 git 分岔 |
| 要讓別的控制器管某欄位，就不在清單宣告它 | server-side apply 的欄位擁有權（[D7](docs/decisions.md)） |
| Secret 只以 SealedSecret 進版控；加密來源與封裝結果同一個 PR | 沒有守門比對兩者是否一致 |
| ResourceQuota 的 `hard` 由 `check-*-quota-headroom.py --write` 產生 | 容量只有一個來源 |
| 沒有 owner 的 Job 帶 TTL 與 `activeDeadlineSeconds` | 完成的 Job 會釘住映像與 quota |
| 本庫是公開倉庫 | 文件、清單、log 與 artifact 不放明文機密與內部位址 |

## 寫法

- 新的 build root 放在 `ci/scripts/validate-kustomize.sh` 探索得到的位置（規則在該檔開頭），否則建置與 lint 看不到它。
- 命名依共用 skill `name-files`；增改 `docs/` 前用 `structure-docs`。
- 決策紀錄只增不改：新增一筆，舊的只更新狀態行。
- 版本、數量、清單這類會變動的值指向來源檔，不抄進文件。
- 圖用 Mermaid，不寫死主題與填色。
- 第三方映像、chart 與 Actions 版本由 Renovate 管理；手動升版前讀 [`renovate.jsonc`](renovate.jsonc) 的排除範圍與人工合併清單。

## Commands

從本庫根執行：

```bash
bash ci/scripts/validate-kustomize.sh
```

```bash
uv run --no-project --with pyyaml bash ci/scripts/run-deploy-gates.sh
```

- 門禁讀映像 label 需要 `GHCR_TOKEN`，或已執行 `gh auth refresh -s read:packages` 的 `gh`。
- CI 另跑的 lint 與掃描，參數以 [`.github/workflows/ci.yml`](.github/workflows/ci.yml) 為準；輸入用 `RENDER_OUT=rendered` 跑第一個指令產生。告警規則的本機跑法在 [`tests/prometheus-rules/run.sh`](tests/prometheus-rules/run.sh) 開頭。

## Safety

先取得使用者同意：

| 動作 | 風險 |
|------|------|
| 刪除清單中的資源 | Argo CD `prune: true` 會刪掉 live 資源 |
| 改 CNPG `Cluster`、`ObjectStore`、PVC | 資料中斷或遺失 |
| 改 `clusters/` | 影響整組 Application |
| 執行 `promote-prod`、`rollback-prod`、推 `prod/*` tag | prod 立即換版 |

`chepb-root` 維持 `default` project（理由：避免 bootstrap 死結，見 `clusters/base/application-chepb-root.yaml`）。`default` 允許的來源與資源種類由 `cluster-deploy` 管理，本庫門禁看不到：在 `clusters/<env>/` 新增未放行的種類前，先在平台庫放行並確認生效，否則 `chepb-root` 整批同步被拒。

## Done when

- `validate-kustomize.sh`、`run-deploy-gates.sh` 全過，PR 的 `ci-ok` 通過。
- 只搬動或重構時：改動前後各 build root 的渲染結果逐位元組相同（`RENDER_OUT` 各跑一次後 `diff -r`）。
