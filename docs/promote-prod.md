---
type: how-to
applies-to: prod
---

# 晉升到 prod 與回退

prod 的 Argo CD 物件（`chepb-root`）與工作負載（`chepb-apps-prod`、`chepb-infrastructure-prod`、`langfuse-prod-helm` 的本庫來源）都追最高版本的 git tag `prod/vX.Y.Z`（`targetRevision: v*`、`tagPrefix: prod/`，Argo CD 的 semver tag tracking）。`main` 上的任何改動都不會進 prod，要等下一次晉升；建 tag 即上線，沒有其他要改的地方。理由見 [decisions.md](decisions.md) D5、D6。

何時晉升由人決定（專案驗收、版本發佈時）；按下之後全自動，不需要人工核准或其他點擊。只有 Maintainer 能執行：能合併 `main` 的人（protected branch `main`）才能按 main pipeline 上的手動 job，protected tag `prod/*` 只有 Maintainer 能建立。權限機制全部是 GitLab Free 功能。

## 名稱對應

| 用在 | 名稱 |
|------|------|
| 目錄、tag 前綴、Argo CD Application | `prod`（`apps/overlays/prod`、`clusters/prod`、`prod/vX.Y.Z`、`chepb-apps-prod`）；staging 為 `staging` |
| GitLab environment | `production`（`deployment_tier: production`）；staging 若建 environment 叫 `staging` |
| CI job、stage | 環境之間的晉升叫 promote（`promote-prod`、`promote-prod-dry-run`，stage `promote`）；回退 `rollback-prod` |
| release | 只指版本 tag `prod/vX.Y.Z` 與它的 GitLab Release |

## 版號

| 動作 | 新 tag |
|------|--------|
| 切換到本庫時的初始內容 | `prod/v0.0.0` |
| 晉升（`promote-prod`） | 目前最高版本的 minor 加一、patch 歸零：`v0.3.1` → `v0.4.0` |
| 回退（`rollback-prod`） | 目前最高版本的 patch 加一，建在要回去的 commit 上：`v0.4.0` → `v0.4.1` |

tag 一經建立不移動、不刪除、不重用。規則的實作在 [`ci/release/prod_tags.py`](../ci/release/prod_tags.py)。

## 在 Argo CD 看目前上線的版本

Argo CD 的 Application 只記錄 commit SHA，不記錄解析出的 tag 名（理由見 [decisions.md](decisions.md) D9）。版本改看資源標籤 `app.kubernetes.io/version`（值如 `v0.4.0`）：Argo CD UI → Applications → `chepb-apps-prod` → 資源樹點任一 Deployment 或 CronJob → Summary 的 Labels（Live Manifest 的 `metadata.labels`）。也可用 UI 資源樹的 Labels 過濾，或：

```bash
kubectl --context twcc-prod -n chepb get deploy -L app.kubernetes.io/version
```

`promote-prod` 算出下一個版號後，把同一個值寫進 `apps/overlays/prod/version/kustomization.yaml`（Component，只有一個 `labels:`，不手改）、MR 標題與 tag 名；回退不產生新值，標籤是被回到的那一版（`prod/v0.4.1` 回到 `v0.3.0` 的內容時顯示 `v0.3.0`）。標籤只寫在資源自己的 metadata，不碰 Pod 模板與 selector，發版不會重啟 Pod。

## 晉升

1. 確認 staging 已就緒：`scripts/ops/check-staging-ready.sh context default`（全部 ✓）。開 GitLab → `thuaisse-lab/chepb-deploy` → Build → Pipelines，選一條 `main` 的 pipeline：它的 commit 就是這次要發的清單，`apps/overlays/staging` 的 `images:` 就是要發的映像（通常選最新一條；Image Updater 的 commit 訊息列出映像與 tag）。
2. 在該 pipeline 的 `promote` stage 按 `promote-prod` 的 Run（或 `glab ci trigger promote-prod --pipeline-id <id>`）。job 依序做完，任何一關失敗就停，prod 不變：
   1. 算出下一個版號（上表），整個 job 只用這一次的結果。staging 的每個 tag 解析成此刻的 digest，寫成 `newTag: <tag>@<digest>`（staging 已帶 digest 的 kc 沿用）。映像與 prod 渲染所讀的目錄都和目前上線的 tag 相同時，到此結束、不晉升。
   2. 契約實檢（`check-app-deploy-contract.py`，清單 lint）。
   3. 有新映像時，對同一組 digest 跑程式碼庫 `container-scan` 同一套 trivy 與門檻，掃五張自建映像（kc 不在閘門內，與程式碼庫相同）；豁免檔取程式碼庫 `main`。
   4. 開晉升 MR（分支 `promote-prod/<pipeline iid>`，squash auto-merge）：有新映像時改 `images:`，並一定把 `apps/overlays/prod/version` 的版本標籤寫成新版號（只發清單變更也一樣）；開 MR 時 GitLab 自動建 MR pipeline（`validate`、`kubeconform`、`kube-linter`、`promtool-rules`），綠燈後 GitLab 以 merge commit 合併；專案的合併方式是 merge commit，Image Updater 推 `main` 不會中斷 auto-merge。40 分鐘內沒合併就失敗。
   5. 在 merge commit 建 annotated tag `prod/vX.Y.Z`，訊息列出上一版、映像、來源與 pipeline。
   6. 為這個 tag 建 GitLab Release（Deploy → Releases）：description 列出上一版、來源 staging commit、每張映像的 tag@digest；asset link 連到 environment `production` 與這次的 job。Releases API 沒有 environment 欄位，以連結關聯。
   7. 晉升後 smoke test（登入、一次檢索、一次問答）：有退步就在同一個 job 自動回退，見[下一節](#晉升後-smoke-test-與自動回退)。前 6 步任何一關失敗 prod 不變；從第 4 步建 tag 起 prod 已在換版，第 7 步失敗代表新版有問題或已被回退。
3. 驗證：Deploy → Releases 有 `prod/vX.Y.Z`；Operate → Environments → `production` 有這次的部署紀錄；叢集上：

   ```bash
   kubectl --context twcc-prod -n argocd get application chepb-root chepb-apps-prod chepb-infrastructure-prod langfuse-prod-helm \
     -o custom-columns=NAME:.metadata.name,REV:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
   ```

   `REV` 是新 tag 指向的 commit，皆 `Synced Healthy`。

## 晉升後 smoke test 與自動回退

建 tag 之後，`promote-prod` 在同一個 job 內驗 prod 的對外網址（`components/cluster-domain` 的 `url-prod`）；實作在 [`ci/release/smoke_prod.py`](../ci/release/smoke_prod.py)（檢查與判定）與 [`verify-prod-promotion.sh`](../ci/release/verify-prod-promotion.sh)（時序與回退）。理由見 [decisions.md](decisions.md) D18。

| 檢查 | 做什麼 | 通過條件 |
|------|--------|----------|
| `frontend` | `GET /` | 200、`text/html` |
| `login` | Keycloak 本地登入表單（`/api/v1/auth/sso/login?idp_hint=`）送出測試帳號 → SSO callback | 拿到 `access_token` cookie，`GET /api/v1/auth/me` 為 200 |
| `version` | 登入後 `GET /api/v1/auth/me` 的回應標頭 `X-Build-Commit` | 嚴格模式（見下）才檢查：等於這次 backend 映像的 commit；否則只顯示觀察到的值 |
| `retrieval` | 登入後 `POST /api/v1/knowledge/retrieval`（`top_k: 3`） | 200 且有命中片段 |
| `qa` | 公開端點 `POST /api/v1/citizen-qa/agui` 問一題 | AG-UI 串流有 `RUN_FINISHED`、沒有 `RUN_ERROR`、`answered` 不是 `false`、答案不是空的 |

**回退只在「退步」時觸發**：同一項檢查在建 tag 之前（prod 還是舊版，`baseline`）通過、晉升後失敗。晉升前就失敗的項目（LLM 上游被封鎖、沒設測試帳號……）回退修不好，不回退，只在輸出標成「既有故障」。

**時序**：建 tag 前跑一次 baseline（兩輪、間隔 30 秒）；建 tag 與 Release 後先等 `SMOKE_SETTLE_SECONDS`（預設 420，涵蓋 Argo CD 輪詢、同步與滾動更新），之後 `SMOKE_WINDOW_SECONDS`（預設 900）內每 `SMOKE_INTERVAL_SECONDS`（預設 60）整套重跑到全過；窗口用完仍失敗才判定。**嚴格模式**：晉升前的 backend 映像已有 `X-Build-Commit`（baseline 的 `version` 嚴格通過）、且這次 backend 映像有換時，改成只等 `SMOKE_STRICT_SETTLE_SECONDS`（預設 120）再重試，窗口 `SMOKE_STRICT_WINDOW_SECONDS`（預設 1500）；`version` 要等到標頭變成新映像的 commit 才通過，窗口內等不到（新 pod 起不來、舊 pod 持續服務）就判退步並回退。baseline 讀不到標頭（映像還不支援）或讀不到映像 revision、或 backend 映像沒換時，維持上面的固定等待，不驗版本。退步就呼叫 `rollback-prod.sh <晉升前的 tag>`（建 patch 加一的 tag；明確指名晉升前正在上線的那一版，不用預設的「上一次晉升」，見「回退」一節），等 `SMOKE_ROLLBACK_SETTLE_SECONDS`（預設 420）後複驗一次。結果（`smoke-baseline.json`、`smoke-after.json`、`smoke-after-rollback.json`）在 job 的 artifacts（`promote/`）。

**job 的 exit code**：

| exit | 意義 | 要做什麼 |
|------|------|----------|
| 0 | 全過 | 無 |
| 1 | 退步；已自動回退（或 `SMOKE_AUTO_ROLLBACK=false` 而未回退） | 看 job log 的退步項目；GitLab Release 上有 `prod/vX.Y.Z` 與回退的新 tag。修好再晉升 |
| 2 | 自動回退本身失敗，或 smoke 沒產出結果 | **立刻處理**：按 `rollback-prod`，或手動建更高版號的 tag（見「回退」） |
| 3 | 沒有退步，但有晉升前就失敗的項目（沒被驗證到） | 新版保留。把既有故障修好（常見：還沒設 `SMOKE_USER`／`SMOKE_PASSWORD`） |

**版本訊號**：`/api/v1/health` 經公網一律 404（`apps/overlays/prod/gateway/httproute-api.yaml`，它會洩露 commit 與依賴狀態，不為這個重開），所以版本訊號走登入後的 `/api/v1/auth/me`：回應標頭 `X-Build-Commit` 是服務中映像的 `GIT_COMMIT`（短 SHA，未登入沒有），與 backend 映像 label `org.opencontainers.image.revision`（完整 SHA）同一次建置寫入，比對用前綴相符。限制：只有 backend 映像有這個訊號；前端、Keycloak 等其他元件的滾動更新沒有版本訊號，仍靠固定等待。backend 的第一次支援這個標頭的晉升（baseline 讀不到標頭）也走固定等待，下一次晉升起才嚴格。滾動更新卡住的情況另有晉升前的 `scripts/ops/check-staging-ready.sh`（兩區跑同一組映像）與上面「在 Argo CD 看目前上線的版本」可確認。

**回退安全**：自動回退把映像與清單都退回晉升前正在上線的那一版（`rollback-prod.sh <晉升前的 tag>`；若曾手動回退再晉升，這與預設的「上一次晉升」不同，後者可能就是當初被退掉的壞版本），資料庫 schema 不退。程式碼庫的 migration 一律 expand/contract（`backend/AGENTS.md`，CI 擋），舊版程式碼能跑在新 schema 上；若這次晉升帶了破壞性 migration（標了 `expand-contract-exempt`），把 `SMOKE_AUTO_ROLLBACK` 設成 `false` 再晉升。

### 一次性設定

1. 在 prod 的 Keycloak 建一個專用的本地測試帳號（不綁真人，只給一個科室的 `knowledge:read`；不要授予管理權限）。
2. 本庫 Settings → CI/CD → Variables 加：

   | 變數 | 設定 |
   |------|------|
   | `SMOKE_USER`、`SMOKE_PASSWORD` | Masked、Protected（只在 protected 的 `main` pipeline 可見） |
   | `SMOKE_DEPT_CODE` | 選填：檢索的科室代碼；省略就用該帳號自己的科室 |
   | `SMOKE_AUTO_ROLLBACK` | 選填：`false` 關掉自動回退（只回報，不回退） |
   | `SMOKE_RETRIEVAL_QUERY`、`SMOKE_QA_QUESTION`、`SMOKE_QA_TIMEOUT` | 選填：檢索詞（預設「廢棄物清理法」）、問答題目、問答逾時秒數（預設 150） |

3. 先按 `promote-prod-dry-run`：它會跑 baseline（唯讀），job log 的 `smoke test：晉升前基準` 區段四項都 ✓ 才算設好。沒設帳號時 `login`、`retrieval` 失敗，之後的晉升會以 exit 3 結束而不回退。

注意：`qa` 每次是一個真實的 LLM 問答（公民問答的 IP 限流是每分鐘 10 次；一次晉升最多 baseline 2 次＋晉升後約 16 次＋回退後 5 次），請求的 User-Agent 是 `chepb-release-smoke/1.0`，日誌與 Langfuse 可據此過濾。本機驗證：`SMOKE_USER=… SMOKE_PASSWORD=… python3 ci/release/smoke_prod.py run --out /tmp/smoke.json --base-url <網址>`（建議對 staging）。

## 回退

晉升後 smoke test 發現退步時會自動執行下面的回退（上一節）。要手動回退，在任一條 `main` pipeline 的 `promote` stage 按 `rollback-prod` 的 Run。它回到「目前上線內容所屬的那次晉升」的前一次晉升：在那個 commit 建一個 patch 加一的新 tag 與對應的 GitLab Release（description 列出回到的版本與映像），Argo CD 改追它。連按兩次就再往前回一版。不重跑掃描：回到的是先前發過的內容。版本標籤是回到的那次晉升的版本，job 會核對它與 tag 名一致才建 tag（早於版本標籤的晉升沒有這個檔，不核對）。

第一次真正回退之前（`rollback-prod` 尚未在 GitLab 上實跑過，邏輯只在本機模擬驗證過）：

1. 確認至少有兩次晉升：`git ls-remote --tags origin 'refs/tags/prod/v*'`。只有 `prod/v0.0.0` 時 `rollback-prod` 會失敗、不建任何 tag。
2. 先在本機算出它會建什麼，與預期的目標版本核對：`git ls-remote --tags origin 'refs/tags/prod/v*' | python3 ci/release/prod_tags.py rollback`（印出「新 tag、commit、回到的 tag、該 commit 所屬的晉升 tag」；要指定回去的版本加 `--to prod/vX.Y.Z`，`rollback-prod.sh` 也接受同一個參數）。
3. 確認要回到的 commit 的 prod 映像仍在 registry（content-addressed tag 不會被刪，但 kc 曾經同 tag 重建）：`git show <回到的 tag>:apps/overlays/prod/kustomization.yaml` 的每個 `tag@digest` 都能 `crane digest`。
4. 按下後依「晉升」第 3 步驗證。

要回到更早或指定的版本，在那個 commit 上手動建更高版號的 tag 即可（Maintainer），效果相同。

## 欄位型態變更

一次發版把某個欄位的型態改變（例如環境變數從 `value` 改成 `valueFrom`），而這個欄位過去曾被 Argo CD 以外的控制器寫過時，server-side apply 只管自己寫過的欄位，不會移除對方遺留的欄位，兩者並存會讓整個 Application 同步失敗。prod v0.1.0 的 `chepb-embedding` `EMBEDDING_NUM_THREADS` 就是這樣：舊版離峰控制器寫了 `value: 6`，新清單改成 `valueFrom`，重試 5 次用完，移除遺留的 `value` 後才同步成功。

CI 在 pull 模式下沒有叢集存取，看不到 live 上其他管理者寫過什麼，所以靠發版前檢查：`promote-prod` 在 job log 與 GitLab Release 的「欄位型態變更（提醒）」列出上一版到這一版 `value`／`valueFrom` 改變的 env 欄位（[`field-type-changes.py`](../ci/release/field-type-changes.py)，只提醒、不阻擋）。列出的欄位若曾被別的控制器寫過：

1. 先合併一個 MR，對該資源加 annotation `argocd.argoproj.io/sync-options: Replace=true`（Argo CD 官方的同步選項，以完整取代的方式套用，清掉其他管理者遺留的欄位），再晉升。
2. 發完後，下一個 MR 拿掉這個 annotation。

不可用在 CRD 與 Namespace（Argo CD 會改用 update，不會取代）。理由見 [decisions.md](decisions.md) D10。

## dry-run（不上線）

在 `main` pipeline 按 `promote-prod-dry-run`。流程同晉升，但開 MR 之前先試推 `dry-run/<pipeline iid>` tag 再刪掉（確認能建 tag），晉升 MR 是 draft：auto-merge 已設、MR pipeline 照跑，不會合併；不建 `prod/*` tag 與 GitLab Release（job log 印出 Release 的內容），也不留部署紀錄。確認 MR 的 pipeline 綠燈後收尾：

```bash
glab api -X POST "projects/thuaisse-lab%2Fchepb-deploy/merge_requests/<mr iid>/cancel_merge_when_pipeline_succeeds"
glab mr close <mr iid>
git push origin --delete promote-prod/<pipeline iid>
```

## 待辦

- 下一次晉升會把 parse worker 的 KEDA 擴縮（取代離峰控制器）與 ApplicationSet 改回 SSA 原生欄位擁有權（拿掉 ignoreDifferences、`RespectIgnoreDifferences`）一起帶進 prod：映像、清單與 `clusters/base` 同在 `main`，晉升時一起成為新的 `prod/v*`。

## 疑難排解

| 症狀 | 處置 |
|------|------|
| 契約實檢紅 | 清單不滿足新 backend 映像的契約：先合併修清單的 MR（staging 的 `validate` 應已同樣紅），再從新的 `main` pipeline 晉升 |
| 解析 digest 失敗 | staging 的 tag 在 registry 不存在（被刪）；等 Image Updater 換成存在的 tag 再晉升 |
| CVE gate 紅 | 掃描擋下時，在程式碼庫修補映像（重建；或依程式碼庫 `security/docs/vuln-exceptions.md` 的豁免治理），新映像經 staging 上線、`check-staging-ready.sh` 通過後再晉升。已在 prod 跑的映像也一樣會擋：每次晉升都掃全部五張 |
| 晉升 MR 逾時 | 看 job log 印出的分支 pipeline：紅就修了再從頭晉升；留下的 MR 與分支 `promote-prod/<iid>` 關掉即可 |
| 建 tag 被拒 | 按下的人不是 Maintainer（protected tag `prod/*`） |
| smoke test 的 `login` 失敗 | 讀 job log 的原因：「未設定 SMOKE_USER」＝變數沒設或不是 protected pipeline；「仍停在登入表單」＝帳密被拒、帳號被 Keycloak 鎖或有待完成的 required action；「找不到帳密表單」＝登入頁導向 IdP 或 Keycloak 改版 |
| smoke test 的 `qa` 失敗 | 看 `RUN_ERROR` 的訊息：上游逾時或斷路器開啟＝LLM 上游問題，不是這次發版（晉升前就失敗則已被判為既有故障，不回退）；`429`＝同一 IP 一分鐘內問太多次 |
| smoke test 的 `version` 失敗 | 「沒有 X-Build-Commit 標頭」＝登入沒成功（先看 `login`）；「服務中的版本是 X，預期 Y」＝新版沒接手（新 pod CrashLoopBackOff、migration 卡住、Argo CD 沒同步）：已自動回退，先查 `chepb-apps-prod` 的 Application 與 backend Deployment 的事件 |
| tag 建了但沒有 GitLab Release | tag 已上線，Release 只是紀錄：job log 有 Release 的內容，以 `glab release create <tag> --notes-file …` 補建 |
| Argo CD 沒換版 | `argocd app get chepb-apps-prod` 看解析出的 revision；tag 名必須是 `prod/v<數字>.<數字>.<數字>` |
