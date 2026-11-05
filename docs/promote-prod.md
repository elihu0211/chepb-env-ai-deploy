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
3. 驗證：Deploy → Releases 有 `prod/vX.Y.Z`；Operate → Environments → `production` 有這次的部署紀錄；叢集上：

   ```bash
   kubectl --context twcc-prod -n argocd get application chepb-root chepb-apps-prod chepb-infrastructure-prod langfuse-prod-helm \
     -o custom-columns=NAME:.metadata.name,REV:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
   ```

   `REV` 是新 tag 指向的 commit，皆 `Synced Healthy`。

## 回退

在任一條 `main` pipeline 的 `promote` stage 按 `rollback-prod` 的 Run。它回到「目前上線內容所屬的那次晉升」的前一次晉升：在那個 commit 建一個 patch 加一的新 tag 與對應的 GitLab Release（description 列出回到的版本與映像），Argo CD 改追它。連按兩次就再往前回一版。不重跑掃描：回到的是先前發過的內容。版本標籤是回到的那次晉升的版本，job 會核對它與 tag 名一致才建 tag（早於版本標籤的晉升沒有這個檔，不核對）。

第一次真正回退之前（`rollback-prod` 尚未在 GitLab 上實跑過，邏輯只在本機模擬驗證過）：

1. 確認至少有兩次晉升：`git ls-remote --tags origin 'refs/tags/prod/v*'`。只有 `prod/v0.0.0` 時 `rollback-prod` 會失敗、不建任何 tag。
2. 先在本機算出它會建什麼，與預期的目標版本核對：`git ls-remote --tags origin 'refs/tags/prod/v*' | python3 ci/release/prod_tags.py rollback`（印出「新 tag、commit、回到的 tag」）。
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
| tag 建了但沒有 GitLab Release | tag 已上線，Release 只是紀錄：job log 有 Release 的內容，以 `glab release create <tag> --notes-file …` 補建 |
| Argo CD 沒換版 | `argocd app get chepb-apps-prod` 看解析出的 revision；tag 名必須是 `prod/v<數字>.<數字>.<數字>` |
