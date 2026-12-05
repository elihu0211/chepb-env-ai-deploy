---
type: how-to
applies-to: prod
---

# 晉升到 prod 與回退

prod 的 Argo CD 物件（`chepb-root`）與工作負載（`chepb-apps-prod`、`chepb-infrastructure-prod`、`langfuse-prod-helm` 的本庫來源）都追最高版本的 git tag `prod/vX.Y.Z`（`targetRevision: v*`、`tagPrefix: prod/`，Argo CD 的 semver tag tracking）。`main` 上的任何改動都不會進 prod，要等下一次晉升；建 tag 即上線，沒有其他要改的地方。理由見 [decisions.md](decisions.md) D5、D6。

何時晉升由人決定（專案驗收、版本發佈時）；在 Actions 手動執行 `promote-prod`，environment `production` 的 required reviewers 核准後，其餘全自動，不需要其他點擊。誰能執行由兩層限制：workflow 只能從 `main` 執行，且執行者是倉庫擁有者或 repo variable `PROMOTERS` 列出的人；environment `production` 要 reviewer 核准。workflow 只用內建 `GITHUB_TOKEN`（不依賴 GitHub App），晉升 commit 與 tag 都直接推送；`prod/*` tag 的 ruleset 只禁止更新與刪除，不限制建立（理由與取捨見 [decisions.md](decisions.md) D22）。設定見 [github-settings.md](github-settings.md)。

## 名稱對應

| 用在 | 名稱 |
|------|------|
| 目錄、tag 前綴、Argo CD Application | `prod`（`apps/overlays/prod`、`clusters/prod`、`prod/vX.Y.Z`、`chepb-apps-prod`）；staging 為 `staging` |
| GitHub environment | `production`；dry-run 用 `production-dry-run`（不需審核、不留 production 的部署紀錄） |
| workflow | 環境之間的晉升叫 promote（`promote-prod`）；回退 `rollback-prod` |
| release | 只指版本 tag `prod/vX.Y.Z` 與它的 GitHub Release |

## 版號

| 動作 | 新 tag |
|------|--------|
| 切換到本庫時的初始內容 | `prod/v0.0.0` |
| 晉升（`promote-prod`） | 目前最高版本的 minor 加一、patch 歸零：`v0.3.1` → `v0.4.0` |
| 回退（`rollback-prod`） | 目前最高版本的 patch 加一，建在要回去的 commit 上：`v0.4.0` → `v0.4.1` |
| hotfix（手動，見下） | 同回退：目前最高版本的 patch 加一，但建在**另一個 commit** 上：`v0.4.0` → `v0.4.1` |

tag 一經建立不移動、不刪除、不重用。規則的實作在 [`ci/release/prod_tags.py`](../ci/release/prod_tags.py)。

### hotfix：只上某個變更、不帶 staging 的其餘內容

`promote-prod` 一律晉升全部 staging 映像與清單，沒有「只上這一項」。要把一項變更單獨上 prod（例如與資料庫遷移不該綁在同一次的備份啟用），手動做：

1. 從目前上線的 tag 切出分支，只帶要上的檔案（`git checkout <main 的 commit> -- <檔案>`），本機跑 `ci/scripts/run-deploy-gates.sh`；用 kustomize 渲染對照上線的 tag，確認差異只有預期的資源。
2. 推分支，確認目標 commit 與遠端相同、遠端沒有更高的 `prod/v*`，再建 annotated tag（patch 加一）：`git tag -a prod/vX.Y.(Z+1) <commit> -m "hotfix: …"`，推 tag 即上線。tag 不能改、不能刪，推之前再核對一次 commit。
3. 版本標籤 `app.kubernetes.io/version` 不變（仍是基底那次晉升的版本，如 `v0.4.0`）；不會有 GitHub Release，需要時手動補。

hotfix 的 commit 不是任何晉升的 commit，所以它自己就是一次「晉升」：預設回退、自動回退（`rollback-prod.sh <晉升前的 tag>`）都能回到它，回退它也只是回到它的基底。回到 hotfix 時，版本標籤由那個 commit 內的檔案決定，必須對得上一個已存在的晉升 tag，否則 `rollback-prod` 失敗、不建 tag。下一次 `promote-prod` 仍以最高版本的 minor 加一（`v0.4.1` → `v0.5.0`），且以最新 `main` 為底，所以 hotfix 的變更必須已經在 `main`（先走 PR 合併、再切 hotfix），否則下一次晉升會把它退掉。

## 在 Argo CD 看目前上線的版本

Argo CD 的 Application 只記錄 commit SHA，不記錄解析出的 tag 名（理由見 [decisions.md](decisions.md) D9）。版本改看資源標籤 `app.kubernetes.io/version`（值如 `v0.4.0`）：Argo CD UI → Applications → `chepb-apps-prod` → 資源樹點任一 Deployment 或 CronJob → Summary 的 Labels（Live Manifest 的 `metadata.labels`）。也可用 UI 資源樹的 Labels 過濾，或：

```bash
kubectl --context twcc-prod -n chepb get deploy -L app.kubernetes.io/version
```

`promote-prod` 算出下一個版號後，把同一個值寫進 `apps/overlays/prod/version/kustomization.yaml`（Component，只有一個 `labels:`，不手改）、commit 標題與 tag 名；回退不產生新值，標籤是被回到的那一版（`prod/v0.4.1` 回到 `v0.3.0` 的內容時顯示 `v0.3.0`）。標籤只寫在資源自己的 metadata，不碰 Pod 模板與 selector，發版不會重啟 Pod。

## 晉升

1. 確認 staging 已就緒：`scripts/ops/check-staging-ready.sh context envcite-staging`（全部 ✓）。確認 `main` 最新的 `ci-ok` 綠燈：`main` 的 commit 就是這次要發的清單，`apps/overlays/staging` 的 `images:` 就是要發的映像（Image Updater 的 commit 訊息列出映像與 tag）。確認程式碼庫 `main` 最新的 `ci` run 全綠：它在 `ci-ok` 之後接 `build`（含 `container-scan`），一次看完，不必另外看 `build`；晉升時不再掃描映像，這是人要看的那一眼（見[掃描把關在哪裡](#掃描把關在哪裡)，理由見 [decisions.md](decisions.md) D25）。
2. Actions → `promote-prod` → Run workflow（分支選 `main`；或 `gh workflow run promote-prod.yml --ref main`），reviewer 核准。workflow 依序做完，任何一關失敗就停，推送之前 prod 不變：
   1. `ci` 對這個 commit 跑與 PR 相同的完整門禁（建置、部署門禁、kubeconform、kube-linter、trivy config、promtool）。
   2. staging 的每個 tag 解析成此刻的 digest，寫成 `newTag: <tag>@<digest>`（staging 已帶 digest 的 kc 沿用）；整個 run 只用這一次的結果。映像與 prod 渲染所讀的目錄都和目前上線的 tag 相同時，到此結束、不晉升。接著契約實檢（`check-app-deploy-contract.py`，清單 lint）。
   3. 記下 prod 現況的 smoke test 基準（baseline）。
   4. 以最新的 `main` 為底做出晉升 commit：改 `images:`，並一定把 `apps/overlays/prod/version` 的版本標籤寫成新版號（只發清單變更也一樣）。在這個 commit 上跑 `validate-kustomize.sh` 與 `run-deploy-gates.sh`（與 `ci` 的建置、部署門禁同一組映像與腳本）：晉升 commit 不經 PR，`GITHUB_TOKEN` 推的 commit 也不會觸發 `ci`，所以這一輪就是它的驗證。
   5. 通過後，把 commit 與 annotated tag `prod/vX.Y.Z`（訊息列出上一版、映像、來源與 run）用**一次 atomic push** 推出：要嘛 `main` 與 tag 都成功，要嘛都沒變。`main` 在驗證期間前進（Image Updater 隨時推 staging overlay）時推送會被拒，workflow 從最新的 `main` 重做並重新驗證，最多 3 次；用完仍被拒就失敗，prod 不變，稍後重跑。**從這一步起 prod 已在換版。**
   6. 為這個 tag 建 GitHub Release：description 列出上一版、來源 staging commit、每張映像的 tag@digest 與這次 run 的連結。Release 建不成只出警告，不影響後面的 smoke test。
   7. 晉升後 smoke test（前端首頁、一次公民問答）：有退步就自動回退，見[下一節](#晉升後-smoke-test-與自動回退)。
3. 驗證：Releases 有 `prod/vX.Y.Z`；Deployments 的 `production` 有這次的部署紀錄；叢集上：

   ```bash
   kubectl --context twcc-prod -n argocd get application chepb-root chepb-apps-prod chepb-infrastructure-prod langfuse-prod-helm \
     -o custom-columns=NAME:.metadata.name,REV:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
   ```

   `REV` 是新 tag 指向的 commit，皆 `Synced Healthy`。

晉升 commit 直接進 `main`、不開 PR，也不會觸發 `ci`；它的驗證就是上面第 4 步。本庫的 `ci` 只在 PR 與晉升時跑，推 `main` 不觸發。上線版本看 Releases 或 Deployments 的 `production`。

## 掃描把關在哪裡

`promote-prod` 不掃描映像（[decisions.md](decisions.md) D22）：掃描由下列三處負責，晉升只信任它們的結果。

| 對象 | 誰掃、何時 | 判準與豁免 | 擋什麼 |
|------|------------|------------|--------|
| 自建五張（backend、frontend、embedding、basemap、parse-worker）與 kc | 程式碼庫 `main` 的 `ci` run 裡的 `build / container-scan`：`ci-ok` 通過後每次新建映像時，對剛以 digest 推出、還沒有 tag 的映像產 SBOM 並套 CVE gate；過了 `publish` 才加內容 tag（tag 已存在而跳過建置的不重掃；kc 的 tag 固定，動到 `services/keycloak` 才建、建了就掃，D26） | CRITICAL／HIGH、`--ignore-unfixed`；豁免（`.trivyignore`、`security/vex/chepb.openvex.json`）與其治理都在程式碼庫 | 程式碼庫 `main` 的 `ci` run 紅燈（`build / container-scan`）：要在程式碼庫修補、重建；紅燈時映像沒有 tag、不會上線 staging（Image Updater 只認內容 tag）；不擋本庫晉升（晉升只信任已上線到 staging 的映像） |
| 第三方映像、kc、ci-tool | 本庫 `audit`（每週與手動執行）：重掃叢集實際會跑的映像（`list-deployed-images.sh`、`scan-deployed-images.sh`） | CRITICAL／HIGH、`--ignore-unfixed`；本庫沒有 CVE 豁免 | 有可修復的漏洞只出 warning，run 維持綠燈；掃不起來才紅燈 |
| 清單設定 | `ci` 的 trivy config（K8s 設定檢查） | CRITICAL／HIGH；豁免只走 `ci/security/trivy-ignore.rego` | PR 與晉升時的 `ci` 紅燈 |

已知範圍限制：`audit` 的清單排除自建五張（它們過去由晉升時重掃，`ci/scripts/list-deployed-images.sh`），所以這五張在 build 之後沒有定期重掃：映像建好後才揭露的 CVE，要等下一次重建才會被程式碼庫的 `container-scan` 看到。要補上，就拿掉那支腳本對自建五張的排除，代價是 `audit` 的掃描時間變長（大映像，未實測，可能要加大 step 的 timeout）。

## 晉升後 smoke test 與自動回退

推送 tag 之後，`promote-prod` 在同一個 workflow 內驗 prod 的對外網址（`components/cluster-domain` 的 `url-prod`）；實作在 [`ci/release/smoke_prod.py`](../ci/release/smoke_prod.py)（檢查與判定）與 [`verify-prod-promotion.sh`](../ci/release/verify-prod-promotion.sh)（時序與回退）。理由見 [decisions.md](decisions.md) D18、D20。

| 檢查 | 做什麼 | 通過條件 |
|------|--------|----------|
| `frontend` | `GET /` | 200、`text/html` |
| `qa` | 公開端點 `POST /api/v1/citizen-qa/agui` 問一題 | AG-UI 串流有 `RUN_FINISHED`、沒有 `RUN_ERROR`、`answered` 不是 `false`、答案不是空的 |

**回退只在「退步」時觸發**：同一項檢查在建 tag 之前（prod 還是舊版，`baseline`）通過、晉升後失敗。晉升前就失敗的項目（LLM 上游被封鎖……）回退修不好，不回退，只在輸出標成「既有故障」。

**時序**：建 tag 前跑一次 baseline（兩輪、間隔 30 秒）；建 tag 與 Release 後先等 `SMOKE_SETTLE_SECONDS`（預設 420，涵蓋 Argo CD 輪詢、同步與滾動更新），之後 `SMOKE_WINDOW_SECONDS`（預設 900）內每 `SMOKE_INTERVAL_SECONDS`（預設 60）整套重跑到全過；窗口用完仍失敗才判定。退步就呼叫 `rollback-prod.sh <晉升前的 tag>`（建 patch 加一的 tag；明確指名晉升前正在上線的那一版，不用預設的「上一次晉升」，見「回退」一節），等 `SMOKE_ROLLBACK_SETTLE_SECONDS`（預設 420）後複驗一次。結果（`smoke-baseline.json`、`smoke-after.json`、`smoke-after-rollback.json`）在 run 的 artifact `promote`。

**promote-prod 最後一步（smoke test）的 exit code**：

| exit | 意義 | 要做什麼 |
|------|------|----------|
| 0 | 全過 | 無 |
| 1 | 退步；已自動回退（或 `SMOKE_AUTO_ROLLBACK=false` 而未回退） | 看 run log 的退步項目；Releases 上有 `prod/vX.Y.Z` 與回退的新 tag。修好再晉升 |
| 2 | 自動回退本身失敗，或 smoke 沒產出結果 | **立刻處理**：執行 `rollback-prod`，或手動建更高版號的 tag（見「回退」） |
| 3 | 沒有退步，但有晉升前就失敗的項目（沒被驗證到） | 新版保留。把既有故障修好（常見：LLM 上游被封鎖，`qa` 失敗） |

**沒有版本訊號**：`/api/v1/health` 經公網一律 404（`apps/overlays/prod/gateway/httproute-api.yaml`，它會洩露 commit 與依賴狀態，不為這個重開），也沒有測試帳號可登入讀 `/api/v1/auth/me` 的 `X-Build-Commit`（D20），所以只能固定等待後驗證：滾動更新卡住（新 pod 起不來、舊 pod 持續服務）時，smoke 驗到的是舊版而通過。這個缺口由晉升前的 `scripts/ops/check-staging-ready.sh`（兩區跑同一組映像）與上面「在 Argo CD 看目前上線的版本」承擔。

**回退安全**：自動回退把映像與清單都退回晉升前正在上線的那一版（`rollback-prod.sh <晉升前的 tag>`；若曾手動回退再晉升，這與預設的「上一次晉升」不同，後者可能就是當初被退掉的壞版本），資料庫 schema 不退。程式碼庫自己的 migration 一律 expand/contract（`backend/AGENTS.md`，CI 擋），舊版程式碼能跑在新 schema 上。下列兩種情況這個前提不成立，晉升時把 `auto_rollback` 取消勾選：

- 這次晉升帶了破壞性 migration（標了 `expand-contract-exempt`）。
- 帶了第三方元件的資料庫遷移，例如 Keycloak 升版（`decisions.md` D27）：它啟動時自動遷移 realm 與資料表，只往前、不能降回舊 tag，舊版不保證能跑在已遷移的資料庫上，要退只能還原備份。晉升前先確認 Postgres 有剛做的、可還原的備份。

### 選填設定

smoke test 不需要任何設定就能跑。要調整時：

| 設定 | 用法 |
|------|------|
| workflow input `auto_rollback` | 取消勾選＝關掉自動回退（只回報，不回退）；帶破壞性 migration 或第三方元件資料庫遷移（Keycloak 升版）的晉升用 |
| repo variables `SMOKE_QA_QUESTION`、`SMOKE_QA_TIMEOUT` | 問答題目、問答逾時秒數（預設 150） |

注意：`qa` 每次是一個真實的 LLM 問答（公民問答的 IP 限流是每分鐘 10 次；一次晉升最多 baseline 2 次＋晉升後約 16 次＋回退後 5 次），請求的 User-Agent 是 `chepb-release-smoke/1.0`，日誌與 Langfuse 可據此過濾。本機驗證：`python3 ci/release/smoke_prod.py run --out /tmp/smoke.json --base-url <網址>`（建議對 staging）。

## 回退

晉升後 smoke test 發現退步時會自動執行下面的回退（上一節）。要手動回退，Actions → `rollback-prod` → Run workflow（分支選 `main`），reviewer 核准。它回到「目前上線內容所屬的那次晉升」的前一次晉升：在那個 commit 建一個 patch 加一的新 tag 與對應的 GitHub Release（description 列出回到的版本與映像），Argo CD 改追它。連按兩次就再往前回一版；input `to` 指定要回到的 tag（`prod/vX.Y.Z`）。不重跑掃描：回到的是先前發過的內容。版本標籤是回到的那次晉升的版本，workflow 會核對它與 tag 名一致才建 tag（早於版本標籤的晉升沒有這個檔，不核對）。

第一次真正回退之前（`rollback-prod` 尚未對真實 prod 實跑過，邏輯在本機以真實的 tag 清單模擬驗證過）：

1. 確認至少有兩次晉升：`git ls-remote --tags origin 'refs/tags/prod/v*'`。只有 `prod/v0.0.0` 時 `rollback-prod` 會失敗、不建任何 tag。
2. 勾選 `dry_run` 先跑一次：它印出會建的 tag、commit、回到的 tag 與版本標籤，不建 tag；與預期的目標版本核對。本機也能算：`git ls-remote --tags origin 'refs/tags/prod/v*' | python3 ci/release/prod_tags.py rollback [--to prod/vX.Y.Z]`。
3. 確認要回到的 commit 的 prod 映像仍在 registry（content-addressed tag 不會被刪，但 kc 曾經同 tag 重建）：`git show <回到的 tag>:apps/overlays/prod/kustomization.yaml` 的每個 `tag@digest` 都能 `crane digest`。
4. 實際執行後依「晉升」第 3 步驗證。

要回到更早或指定的版本，也可以在那個 commit 上手動建更高版號的 tag（有本庫寫入權即可：`prod/*` 的 ruleset 只禁止更新與刪除既有 tag），效果相同。

## 欄位型態變更

一次發版把某個欄位的型態改變（例如環境變數從 `value` 改成 `valueFrom`），而這個欄位過去曾被 Argo CD 以外的控制器寫過時，server-side apply 只管自己寫過的欄位，不會移除對方遺留的欄位，兩者並存會讓整個 Application 同步失敗。prod v0.1.0 的 `chepb-embedding` `EMBEDDING_NUM_THREADS` 就是這樣：舊版離峰控制器寫了 `value: 6`，新清單改成 `valueFrom`，重試 5 次用完，移除遺留的 `value` 後才同步成功。

CI 在 pull 模式下沒有叢集存取，看不到 live 上其他管理者寫過什麼，所以靠發版前檢查：`promote-prod` 在 run log 與 GitHub Release 的「欄位型態變更（提醒）」列出上一版到這一版 `value`／`valueFrom` 改變的 env 欄位（[`field-type-changes.py`](../ci/release/field-type-changes.py)，只提醒、不阻擋）。列出的欄位若曾被別的控制器寫過：

1. 先合併一個 PR，對該資源加 annotation `argocd.argoproj.io/sync-options: Replace=true`（Argo CD 官方的同步選項，以完整取代的方式套用，清掉其他管理者遺留的欄位），再晉升。
2. 發完後，下一個 PR 拿掉這個 annotation。

不可用在 CRD 與 Namespace（Argo CD 會改用 update，不會取代）。理由見 [decisions.md](decisions.md) D10。

## dry-run（不上線）

執行 `promote-prod` 時勾選 `dry_run`（environment 是 `production-dry-run`，不需審核）。流程同晉升，做完解析 digest、契約實檢、baseline、晉升 commit 與推送前的建置與部署門禁，然後**不推送**：run log 印出將推送的 commit 與 `prod` overlay 的 diff、將建的 tag 與 Release 的內容，並用 `git push --dry-run` 確認權杖推得了 `main` 與 tag。不建 `prod/*` tag 與 Release，不跑 smoke test，也不在 `production` 留部署紀錄。run 成功就表示整條流程（到推送為止）通得過。`rollback-prod` 的 dry-run 只印出會建什麼 tag。

## 待辦

- 下一次晉升會把 parse worker 的 KEDA 擴縮（取代離峰控制器）與 ApplicationSet 改回 SSA 原生欄位擁有權（拿掉 ignoreDifferences、`RespectIgnoreDifferences`）一起帶進 prod：映像、清單與 `clusters/base` 同在 `main`，晉升時一起成為新的 `prod/v*`。

## 疑難排解

| 症狀 | 處置 |
|------|------|
| 契約實檢紅 | 清單不滿足新 backend 映像的契約：先合併修清單的 PR（staging 的 `ci` 應已同樣紅），再從新的 `main` 晉升 |
| 解析 digest 失敗 | staging 的 tag 在 registry 不存在（被刪），或 `GHCR_TOKEN` 沒有該套件的讀取權；等 Image Updater 換成存在的 tag 再晉升 |
| 晉升 commit 的建置或部署門禁紅 | 看 run log 的 `run-deploy-gates` 輸出：多半是 `main` 上的清單與要發的 digest 不相容（契約、digest 存在性）。修好清單合併後再晉升；沒有東西被推送，prod 不變 |
| 推送被拒，訊息說 main 沒有前進 | 權限或 ruleset：`main` 設了「必須經 PR」或「必要檢查」，`GITHUB_TOKEN` 繞不過，把那兩條拿掉（[github-settings.md](github-settings.md)）；或 workflow 的 `permissions: contents: write` 被組織層級的政策壓掉 |
| `main` 又前進了（3 次都是） | Image Updater 在這段時間一直推 `main`；沒有東西被推送，稍後重跑 |
| 推送被拒，tag 已存在 | 有人手動建了更高的 `prod/v*`：`git ls-remote --tags origin 'refs/tags/prod/v*'` 看最高版本，確認那是預期的之後重跑（會重新算版號） |
| smoke test 的 `qa` 失敗 | 看 `RUN_ERROR` 的訊息：上游逾時或斷路器開啟＝LLM 上游問題，不是這次發版（晉升前就失敗則已被判為既有故障，不回退）；`429`＝同一 IP 一分鐘內問太多次 |
| tag 建了但沒有 Release | tag 已上線，Release 只是紀錄（run 有警告）：run log 有 Release 的內容，以 `gh release create <tag> --verify-tag --notes-file …` 補建 |
| Argo CD 沒換版 | `argocd app get chepb-apps-prod` 看解析出的 revision；tag 名必須是 `prod/v<數字>.<數字>.<數字>` |
