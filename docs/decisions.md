---
type: explanation
applies-to: staging, prod
---

# 部署決策紀錄

只增不改：要改就新增一筆，並把舊的標為「已取代」。

## D1 prod 以 CI 守門取代人工核准

- 狀態：已採用（2026-11-04）
- 背景：本庫的 MR 一律 squash auto-merge，由 AI 開、AI 合併。
- 決定：prod 的晉升不設人工核准、不設 CODEOWNERS。按下 `promote-prod`（D6）之後由原生工具把關，任何一項失敗就不發：
  1. digest 解析：每張映像釘成 `<tag>@<digest>`，解析不到就停（D3）。
  2. container scan：對同一組 digest 跑程式碼庫 `container-scan` 同一套 trivy 與門檻。
  3. 分支 pipeline：`kustomize build`（`validate`）、`kubeconform`、`kube-linter`、`promtool-rules`；專案設定「pipeline 成功才能合併」。
  - 契約實檢（`check-app-deploy-contract.py`）照跑，但它是清單 lint，不是安全邊界。
- 取捨：放棄「人看過 diff」這道關卡，換取無人值守的晉升。映像 MR 只改 `apps/overlays/prod/kustomization.yaml` 的 `images:`，內容由腳本從 staging 推導，人工審查能多看出的東西有限；看不出的（映像行為）由 staging 先上線承擔。
- 被否決：CODEOWNERS＋code owner approval（需要兩位 Maintainer 輪流核准，與無人值守衝突）。

## D2 staging Image Updater 的寫入權與 prod 隔離

- 狀態：已採用（2026-11-04）
- 背景：Image Updater 以有寫入權、被 `main` 保護放行的 deploy key 直接 push `main`；GitLab 的分支保護不分路徑。
- 決定：prod 的一切（`chepb-root` 與工作負載）只追 `prod/v*` tag（D5），`main` 上的 commit 進不了 prod。`prod/*` 是 protected tag，只有 Maintainer 能建立，deploy key 不能。隔離由 Argo CD 的 tag tracking 與 GitLab 的 protected tag 從結構上成立，不靠事後檢查。
- 被否決：在 `main` 加 CI 守門檢查 Image Updater 的 commit 路徑（事後偵測、可被偽造作者繞過；在 tag 追蹤之下已不需要）；Image Updater 寫回到獨立分支再開 MR（staging 就不再自動上線）。

## D3 prod 的映像以 digest 釘選

- 狀態：已採用（2026-11-04）
- 背景：Argo CD 官方建議每個 git revision 上的 manifest 都是不可變的。只寫 tag 時，同一 tag 重建會讓同一個 revision 跑出不同映像；kc 就發生過同 tag 重建、舊 digest 隨即被刪，prod 的 manifest 指向不存在的映像。
- 決定：晉升時把 staging 的 tag 解析成 digest，prod 寫 `newTag: <tag>@<digest>`；掃描與契約實檢都對這組 digest 跑，合併的也是同一組。staging 維持 tag（Image Updater 的 `newest-build` 以 tag 判斷新舊），kc 由 Image Updater 以 `digest` 策略帶 digest。

## D4 目錄依環境命名

- 狀態：已採用（2026-11-04）
- 決定：`clusters/` 下的目錄以環境（`staging`、`prod`）命名，不以叢集位置（staging-server、TWCC）命名；叢集位置只出現在說明叢集在哪裡的地方（`clusters/README.md`、`capacity/`）。`clusters/prod` 在 prod 切換前改名；`clusters/staging-server` → `clusters/staging` 分兩步搬（先新增並讓 `chepb-root` 改指新路徑，確認 Synced 後再刪舊目錄），過程不 prune。

## D5 prod 追 `prod/v*` tag（Argo CD semver tag tracking）

- 狀態：已採用（2026-11-04）
- 背景：prod 追 `main` 時，任何改到兩區共用的 `apps/base`、`infrastructure/base`、prod overlay 或 `clusters/prod` 的 MR，合併當下就上 prod，沒有經過晉升；這與 D6 衝突。Argo CD 官方建議每個 git revision 上的 manifest 都是不可變的。
- 決定：prod 的 `chepb-root`、`chepb-apps`／`chepb-infrastructure` 的 prod element、`langfuse-prod-helm` 的本庫來源，全部 `targetRevision: v*`、`tagPrefix: prod/`：Argo CD（v3.5 起原生）只看 `prod/` 前綴的 tag，取最高的 semver。晉升＝建一個更高版號的 tag；回退＝在舊 commit 上建一個更高版號的 tag（roll-forward），既有 tag 不動。版號規則見 [promote-prod.md](promote-prod.md)。staging 仍追 `main`。
- `prod/v0.0.0`：切換時 prod 從程式碼庫的 `deploy/prod` 接手，`prod/v0.0.0` 建在 prod 整棵樹（apps、infrastructure、langfuse、共用的 base 與 `clusters/prod`）與凍結點 `deploy/prod` 逐位元組相同的 commit 上。切換前程式碼庫的 `chepb-infrastructure-prod` 追程式碼庫 `main`，已帶上 `deploy/prod` 之後、尚未隨映像晉升的 infra 變更；這些不算已上線的內容（prod 只在晉升時變更），在 `prod/v0.0.0` 退回 `deploy/prod` 的版本，下一次晉升再帶上。
- 取捨：`main` 上的清單與 prod 實際跑的可以不同；要看 prod 跑的是什麼，看最高的 `prod/v*` tag，不是 `main`。
- 被否決：在 git 裡寫一個「prod 追哪個 tag」的檔案再開 MR 去改（多一個 MR、多一道補丁守門，Argo CD 已原生支援 tag 追蹤）；追可移動的 tag（同一個 revision 名稱指向不同內容，違反不可變）。

## D6 prod 採 continuous delivery：人決定何時晉升，晉升本身全自動

- 狀態：已採用（2026-11-04）
- 決定：prod 不自動晉升。`promote-prod` 是 `when: manual` 的 job，宣告 `environment: production`（部署紀錄；GitLab 的 protected environment 是 Premium 功能，不用），由人在專案驗收、版本發佈時按下；之後 digest 解析、契約實檢、container scan、映像 MR、`prod/v*` tag 全部自動（D1）。GitLab Environments 保留每次晉升與回退（`rollback-prod`）的部署紀錄，每個 `prod/vX.Y.Z` 另有 GitLab Release（description 列出映像的 tag@digest 與來源 staging commit）作為原生的晉升紀錄與 changelog。
- 權限只用 Free 功能：protected branch `main`（只有 Maintainers 能 merge）決定誰能執行 main pipeline 上的手動 job，protected tag `prod/*`（只有 Maintainers 能建立）決定誰能發 tag。專案的合併方式是 merge commit：Image Updater 頻繁推 `main` 時，fast-forward 會讓 auto-merge 一直被「目標分支已更新」打斷；merge commit 不需要 rebase，晉升只改 prod overlay、Image Updater 只改 staging overlay，不衝突。
- 名稱：環境之間的晉升叫 promote（job、stage）；release 只指版本 tag 與 GitLab Release。目錄與 tag 用 `prod`，GitLab environment 用官方 tier 名稱 `production`（[promote-prod.md](promote-prod.md)）。
- 對照：staging 是 continuous deployment（Image Updater 偵測到新映像就上線）；prod 是 continuous delivery（隨時可發，發不發由人決定）。
- 被否決：prod 也用 Image Updater 自動上線（繞過晉升時機的決定，也繞過只在晉升時跑的 container scan）。

## D7 Argo CD 的欄位擁有權交給 SSA，不用 ignoreDifferences

- 狀態：已採用（2026-11-04）
- 背景：parse worker 的副本數原本由離峰控制器改寫，ApplicationSet 以 ignoreDifferences 加 `RespectIgnoreDifferences=true` 讓 Argo CD 不蓋回；改由 KEDA 擴縮後，這套忽略規則沒有存在的理由。
- 決定：`ServerSideApply`＋`ServerSideDiff` 只比對、只寫清單有宣告的欄位；要讓某欄位歸別人管（autoscaler 經 scale 子資源寫的 replicas、controller 寫的 annotation），就不在清單宣告它，不加 ignore。來源是程式碼庫 196fd6dea8，與 KEDA 清單同一個 MR 進 `main`。
- 生效：staging 合併即生效；prod 的 `chepb-root` 追 `prod/v*`（D5），在下一次晉升時與 KEDA 映像、清單一起生效，不會出現 Argo CD 物件與工作負載版本錯開。


## D8 清單指名的 CLI 必須在映像的契約內，prod 等第一次晉升後再強制

- 背景：Job／CronJob 以 `python -m chepb.cli.<模組>` 啟動，模組名打錯或被應用刪掉，要到排程跑起來才 `ModuleNotFoundError`。應用契約新增 `backend.cli_modules`（程式碼庫 !4711，由程式推導）。
- 決定：`check-app-deploy-contract.py` 掃 `apps/` 所有 yaml 的 `chepb.cli.*` 引用，每一個都要在契約的 `cli_modules` 內；掃不到任何引用時視為守門空轉而失敗。
- 強制範圍：`CLI_MODULES_REQUIRED_OVERLAYS` 目前只有 staging。prod 的 backend 映像早於該欄位，欄位缺席時只略過並印出訊息；清單 base 兩區共用，staging 驗的是同一批 CLI 名稱，沒有漏洞。
- 待辦：第一次晉升把帶 `cli_modules` 的映像送進 prod 後，把 `apps/overlays/prod` 加進 `CLI_MODULES_REQUIRED_OVERLAYS`，讓缺欄位也變成錯誤。
