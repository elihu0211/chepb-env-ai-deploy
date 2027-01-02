---
type: explanation
applies-to: staging, prod
---

# 部署決策紀錄

只增不改：要改就新增一筆，並把舊的標為「已取代」。

## D1 prod 以 CI 守門取代人工核准

- 狀態：已採用（2026-11-04）；第 2、3 點（晉升時掃描、分支 pipeline）由 D22 取代
- 背景：本庫的 MR 一律 squash auto-merge，由 AI 開、AI 合併。
- 決定：prod 的晉升不設人工核准、不設 CODEOWNERS。按下 `promote-prod`（D6）之後由原生工具把關，任何一項失敗就不發：
  1. digest 解析：每張映像釘成 `<tag>@<digest>`，解析不到就停（D3）。
  2. container scan：對同一組 digest 跑程式碼庫 `container-scan` 同一套 trivy 與門檻。
  3. 分支 pipeline：`kustomize build`（`validate`）、`kubeconform`、`kube-linter`、`promtool-rules`；專案設定「pipeline 成功才能合併」。
  - 契約實檢（`check-app-deploy-contract.py`）照跑，但它是清單 lint，不是安全邊界。
- 取捨：放棄「人看過 diff」這道關卡，換取無人值守的晉升。映像 MR 只改 `apps/overlays/prod/kustomization.yaml` 的 `images:`，內容由腳本從 staging 推導，人工審查能多看出的東西有限；看不出的（映像行為）由 staging 先上線承擔。
- 被否決：CODEOWNERS＋code owner approval（需要兩位 Maintainer 輪流核准，與無人值守衝突）。

## D2 staging Image Updater 的寫入權與 prod 隔離

- 狀態：已採用（2026-11-04）；平台機制由 D21 取代；建 tag 的限制由 D22 放寬
- 背景：Image Updater 以有寫入權、被 `main` 保護放行的 deploy key 直接 push `main`；分支保護不分路徑。
- 決定：prod 的一切（`chepb-root` 與工作負載）只追 `prod/v*` tag（D5），`main` 上的 commit 進不了 prod。`prod/*` 是受保護的 tag，只有指定身分能建立，deploy key 不能。隔離由 Argo CD 的 tag tracking 與 tag 保護從結構上成立，不靠事後檢查。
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

- 狀態：已採用（2026-11-04）；平台機制由 D21 取代；staging 自動上線的條件（只收 `ci` 全綠、掃描通過的 `main`）由 D25 補充
- 決定：prod 不自動晉升。`promote-prod` 是 `when: manual` 的 job，宣告 `environment: production`（部署紀錄；原託管平台的 protected environment 是付費功能，不用），由人在專案驗收、版本發佈時按下；之後 digest 解析、契約實檢、container scan、映像 MR、`prod/v*` tag 全部自動（D1）。Environments 保留每次晉升與回退（`rollback-prod`）的部署紀錄，每個 `prod/vX.Y.Z` 另有 Release（description 列出映像的 tag@digest 與來源 staging commit）作為原生的晉升紀錄與 changelog。
- 權限只用 Free 功能：protected branch `main`（只有 Maintainers 能 merge）決定誰能執行 main pipeline 上的手動 job，protected tag `prod/*`（只有 Maintainers 能建立）決定誰能發 tag。專案的合併方式是 merge commit：Image Updater 頻繁推 `main` 時，fast-forward 會讓 auto-merge 一直被「目標分支已更新」打斷；merge commit 不需要 rebase，晉升只改 prod overlay、Image Updater 只改 staging overlay，不衝突。
- 名稱：環境之間的晉升叫 promote（job、stage）；release 只指版本 tag 與 Release。目錄與 tag 用 `prod`，environment 用官方 tier 名稱 `production`（[promote-prod.md](promote-prod.md)）。
- 對照：staging 是 continuous deployment（Image Updater 偵測到新映像就上線）；prod 是 continuous delivery（隨時可發，發不發由人決定）。
- 被否決：prod 也用 Image Updater 自動上線（繞過晉升時機的決定，也繞過只在晉升時跑的 container scan）。

## D7 Argo CD 的欄位擁有權交給 SSA，不用 ignoreDifferences

- 狀態：已採用（2026-11-04）
- 背景：parse worker 的副本數原本由離峰控制器改寫，ApplicationSet 以 ignoreDifferences 加 `RespectIgnoreDifferences=true` 讓 Argo CD 不蓋回；改由 KEDA 擴縮後，這套忽略規則沒有存在的理由。
- 決定：`ServerSideApply`＋`ServerSideDiff` 只比對、只寫清單有宣告的欄位；要讓某欄位歸別人管（autoscaler 經 scale 子資源寫的 replicas、controller 寫的 annotation），就不在清單宣告它，不加 ignore。來源是程式碼庫 196fd6dea8，與 KEDA 清單同一個 MR 進 `main`。
- 生效：staging 合併即生效；prod 的 `chepb-root` 追 `prod/v*`（D5），在下一次晉升時與 KEDA 映像、清單一起生效，不會出現 Argo CD 物件與工作負載版本錯開。


## D8 清單指名的 CLI 必須在映像的契約內，只對 staging 實檢

- 狀態：已採用
- 背景：Job／CronJob 以 `python -m chepb.cli.<模組>` 啟動，模組名打錯或被應用刪掉，要到排程跑起來才 `ModuleNotFoundError`。應用契約新增 `backend.cli_modules`（程式碼庫 !4711，由程式推導）。
- 決定：`check-app-deploy-contract.py` 掃 `apps/` 所有 yaml 的 `chepb.cli.*` 引用，每一個都要在契約的 `cli_modules` 內；掃不到任何引用時視為守門空轉而失敗。
- 強制範圍：`CLI_MODULES_REQUIRED_OVERLAYS` 只有 staging，其餘 overlay 一律略過並印出訊息。清單 base 兩區共用，掃的是 `apps/` 全部 yaml（含 prod 專屬檔），staging 驗的是同一批 CLI 名稱，沒有漏洞。
- 為什麼 prod 不實檢（2026-11-10 修正）：原本只在 prod 的契約缺欄位時略過，並預告「第一次晉升後把 prod 加進來」。prod 的映像帶了 `cli_modules` 之後，每次新增 CLI 的 CronJob 都讓 prod overlay 紅：prod 追 `prod/v*` tag，main 上的新清單要等下一次晉升才進 prod，而晉升同時把 prod 的 backend 換成 staging 當下的那張；`promote-prod` 又 `needs: validate`，於是 prod 要晉升才有新模組、晉升要 validate 綠，死鎖（與 Postgres 映像一致性同型，`3cb3dc8` 已對它做過同樣的處理，見 `POSTGRES_IMAGE_OVERLAYS`）。prod 將要跑的組合是「main 的清單 ＋ staging 的 backend」，staging 的比對已涵蓋它。**不要**照舊待辦把 prod 加進來。

## D9 prod 的版本號：tag 是唯一來源，在 Argo CD 以資源標籤 `app.kubernetes.io/version` 顯示

- 狀態：已採用（2026-11-04）
- 背景：prod 追 `prod/v*` tag（D5），但 Argo CD UI 只顯示解析後的 commit SHA，看不出上線的是哪一版。對 v3.5.3 與 `twcc-prod` 唯讀查證（`kubectl get application -o yaml`）：
  - `status.sync.revision`、`status.history[].revision`、`status.operationState.syncResult.revision` 都只存 commit SHA；解析出的 tag 名不寫進任何 status 欄位，UI 的 Application 詳情與 History and rollback 因此只有 SHA。`spec.source` 顯示的是模式（`tagPrefix` ＋ `targetRevision: v*`），不是解析結果。
  - `spec.info`（UI 的 Info 區塊）是 spec 裡的靜態鍵值；ApplicationSet 的 template 只能代入 generator 的參數，generator 拿不到「Argo CD 此刻解析出的 tag」，所以無法動態帶入。
  - Release 與 Environments 已記錄每次晉升，但只在託管平台；在 Argo CD 這邊看不到，回答不了「叢集上現在跑的是哪一版」。
  - 結論：Argo CD 沒有原生方式在 Application 層顯示 tag 名。
- 決定：用 Kubernetes 標準 label `app.kubernetes.io/version`。`apps/overlays/prod/version/`（一個只有 `labels:` 的 Kustomize Component）以 `includeSelectors` 與 `includeTemplates` 皆 false 的 `labels` 轉換器，只把版本寫在每個資源自己的 `metadata.labels`，不進 Pod 模板與 selector；Argo CD 資源樹的每個資源（Deployment、CronJob……）的 Summary／Live Manifest 就看得到。值只由 `promote-prod` 在算出下一個版號（`prod_tags.py next`）之後，用 `kustomize edit add label` 寫入，與 tag 名、MR 標題由同一個變數而來；人不手寫。
- 不重啟 Pod：渲染前後逐資源比對（`apps/overlays/prod`，174 個資源全部標到；staging 渲染不變），差異只有 `metadata.labels` 多一個 `app.kubernetes.io/version`；`spec.template`、`spec.selector`、`jobTemplate`、ConfigMap 內容與名稱的 hash 全部相同。
- 取捨：
  - 每次晉升都要有一個提交帶新版號，所以「只改清單」的晉升也走 MR，tag 一律建在 MR 的合併 commit（原本只發清單變更時 tag 建在 pipeline 的 commit）。
  - 回退在舊 commit 上建新 tag，不產生新提交：標籤值是「內容所屬那次晉升」的版本。`prod/v0.4.1`（回到 `v0.3.0` 的內容）顯示 `v0.3.0`，這正是 prod 實際跑的內容。早於本決定的晉升沒有標籤。
  - 每次晉升，所有 prod 資源的 metadata 都會被 Argo CD 更新一次（server-side apply），Pod 不受影響。
- 被否決：`commonLabels`／`labels` 預設行為與 `commonAnnotations`（會寫進 Pod 模板與 selector，每次發版全部重啟；selector 還不可變）；在 git 另存一份版本檔由人維護（多個來源）；Application 的 `spec.info`（靜態，無法帶入解析結果）；以 CI 呼叫 Argo CD API 或 kubectl 改寫 Application（叢集只由 Argo CD 依 git 同步，且是補丁式做法）。

## D10 欄位型態變更：發版前提示，該次發版用 `Replace=true`

- 狀態：已採用（2026-11-04）
- 背景：server-side apply 只管 Argo CD 自己寫過的欄位，不會移除別的控制器遺留的欄位。發版把欄位型態改變（`value` → `valueFrom`）時，兩者並存，整個 Application 同步失敗。prod v0.1.0 的 `chepb-embedding` `EMBEDDING_NUM_THREADS` 即如此：舊離峰控制器寫了 `value: 6`，重試 5 次用完，移除遺留的 `value` 後才同步成功。
- 決定：該次發版對該資源加 `argocd.argoproj.io/sync-options: Replace=true`（官方同步選項，完整取代，清掉遺留欄位），發完後在下一個 MR 拿掉；不可用在 CRD 與 Namespace。CI 沒有叢集存取，看不到 live 的其他寫入者，所以不做阻擋：`promote-prod` 比對上一版與這一版的渲染，在發版摘要列出 env 欄位 `value`／`valueFrom` 改變的項目作為提醒。`promote-prod` 的合併邏輯不變。
- 被否決：事後手動修改 live 資源（違反「叢集只由 Argo CD 依 git 同步」，修正不留在 git，下一個遇到的人不知道；也是補丁式處置）；阻擋式檢查（CI 看不到 live，會誤擋沒有遺留欄位的情況）。

## D11 parse worker 依通道拆成獨立 Deployment，通道鍵先於映像上線

- 狀態：已採用（2026-11-04）。超大檔上限 1 與資料庫層全艦隊上限由 D12 取代，通道拆分仍有效。
- 背景：prod/v0.8.0 晉升 2 分鐘內 parse-worker 三個 pod 因 OOM 被殺（limit 8Gi，exit 137）：同一個 pod 同時跑一般與超大檔兩個解析進程，記憶體峰值疊加。補圖也在同一個行程裡，與解析共用 pod 的資源。
- 決定：程式的 `KB_PARSE_WORKER_LANE`（`general`／`oversize`／`vision`，必填、沒有預設值）讓一個行程只服務一條通道，部署側一條通道一個 Deployment（`apps/base/parse-worker/{general,oversize,vision}`，共用 pod 規格在 `common/`），各自明寫通道鍵與各自的 KEDA、VPA。`oversize` 與 `vision` 縮到 0、上限 1（全艦隊並行上限在資料庫層強制）；`oversize` 與 `general` 一樣受線上閘門約束，有人在線時只有 `general` 燒核，`check-*-quota-headroom` 的 CPU 加總把三個 Deployment 一起算。`check-workload-runtime-expectations` 釘住三個 Deployment 各自明寫不同的通道。
- 滾出順序（已完成，2026-11-04）：通道鍵在舊映像下會被忽略，舊映像的行程一律全開，所以映像換新之前新 Deployment 不能起來。`oversize`、`vision` 先以 `replicas: 0` 上線（此時還沒有它們的 ScaledObject），`general` 照舊運作；程式碼庫的 MR 合併、staging 換上新映像並確認後，下一個 MR 加入兩個 ScaledObject 並拿掉 `replicas: 0`。兩個 MR 之間不要按 `promote-prod`：prod 會得到新映像但沒有人領超大檔與補圖。
- 不用 KEDA 的 `autoscaling.keda.sh/paused-replicas`：Argo CD 把被暫停的 ScaledObject 視為 Suspended（不是 Healthy），sync 會一直等它，整個 `chepb-apps-<env>` 卡在 Running（2026-11-04 !42 合併後 staging 與 prod 都發生）。
- 取捨：`oversize` 有人在線時縮到 0，超大檔在白天可能排很久，在途那份由檢查點續跑；換取線上精排與嵌入不被第二組解析 CPU 搶走（`general` 1 × 3 核 + `oversize` 3 核會讓 prod 的 CPU 加總超出可配置核數）。要讓它白天也跑，得先調降嵌入的 thread budget 或加節點。
- 被否決：全部通道留在同一個 Deployment 只調大 limit（把 OOM 推遲，疊加峰值仍在）；清單先把新 Deployment 以 0 副本寫死（KEDA 管副本，手寫 `replicas: 0` 會被 KEDA 接手而無效）；先合程式碼再合清單（映像換新後沒有通道鍵的 `general` 會拒絕啟動，staging 的解析中斷到清單合併為止）。

## D12 只剩大檔時，超大檔用一般通道的離峰預算

- 狀態：已採用（2026-11-07）
- 背景：超大檔的並行數曾經同時寫在兩處：KEDA 的 `maxReplicaCount: 1`，以及程式的 `KB_PARSE_OVERSIZE_CONCURRENCY`（資料庫層全艦隊上限 1）。小檔排完之後，一般通道的副本閒著，大檔仍一次只能解析一份。程式庫 `b475930` 起該上限預設為 0，並行數只剩副本數。
- 決定：超大檔 ScaledObject 在有人問答時為 0；沒人用且小檔還在排時為 1；沒人用且沒有小檔時等於大檔數，上限與該區一般通道的 `maxReplicaCount` 相同（兩區都是 3）。一般通道不領大檔。配額記兩條式子的聯合尖峰（有小檔為 3+1，只剩大檔為 1+3），不把兩個上限相加。
- 取捨：有人在問答、又沒有小檔時，大檔暫停。那 1 個常駐的一般通道副本只做孤兒對帳。要它白天也領大檔，就得讓一個行程跨通道，通道拆分會退回 D11 要避開的形狀。
- 被否決：在 worker 裡加「小檔佇列是空的才領大檔」（通道邊界上的補丁）；把超大檔上限直接改成 3 並讓配額把兩個上限相加（正式區服務配額已頂在節點預算，多算的 6Gi 放不進去）。

## D13 前置依賴資源的 Sync Wave 扁平化（統一收斂為 -1）

- 狀態：已採用（2026-11-08）
- 背景：負向 sync-wave 原本分散在 `-5`（PriorityClasses）、`-3`（SealedSecrets）、`-2`（ServiceAccount、ConfigMap seed）。這導致 Argo CD 在進入核心工作負載（Wave 0）之前，必須層層等待三個波次各自通過 reconcile 與健康判定，人為拉長了每次 GitOps 交付的收斂時間，且若中途某一前置物件狀態稍有抖動，便引發連鎖卡死。
- 決定：所有在工作負載 Pod 啟動前必須就緒的靜態資源，彼此之間沒有嚴格的因果依賴鏈，統一整合為單一波次 `argocd.argoproj.io/sync-wave: "-1"`（前置層）。包含 PriorityClasses、SealedSecrets、ServiceAccount 與靜態 ConfigMap seed 一併在此波次建立。正向波次亦將 Gotenberg 由 `wave 3` 調整為 `wave 2`，消除無任務的空窗等待，同時維持原滾動更新防 CPU 尖峰保護。
- 取捨：前置資源在同一個波次並行套用，若 SealedSecret 與 PriorityClass 同時提交，Kube-apiserver 在同一個批次處理；兩者在 API 層面本來就無相依性，完全安全。
- 被否決：維持多階層負向 wave（無實質因果依賴，純屬防禦性過度設計，增加部署時間）；將前置資源全部移除 wave 混入 wave 0（Pod 啟動時可能偶發撞上 Secret 或 PriorityClass 尚未生效的短暫競態）。

## D14 Pod 探針消除 startupProbe 成功後的殘留 initialDelaySeconds

- 狀態：已採用（2026-11-08）
- 背景：Kubernetes 官方規範中，`startupProbe` 的核心目的即為取代不確定且粗暴的 `initialDelaySeconds`。但 `backend`、`frontend`、`litellm` 的清單在定義了 `startupProbe` 之後，其 `livenessProbe` 與 `readinessProbe` 仍殘留了 `initialDelaySeconds`（10~30s）。這導致應用雖然在數秒內啟動完畢且 startup 通過，kubelet 卻仍被強制扣留數十秒才開始執行 readiness 探測，嚴重拖慢 RollingUpdate 滾動更新收斂速度，並且是先前滾動更新期間 HPA 抓無 metrics 閃爍 Degraded 的底層主因。
- 決定：凡定義 `startupProbe` 的工作負載，其 `livenessProbe` 與 `readinessProbe` 嚴格禁止設定 `initialDelaySeconds`。`startupProbe` 一旦成功，kubelet 立即無縫切換至 `liveness` 與 `readiness` 開始探測。此設計與專案內已有的 `keycloak` 與 `embedding` 現代探針標準完全對齊。
- 取捨：應用如果極早期發生短暫抖動，readiness 探針會即時捕捉到；但此行為原本就是 readiness 的預期職責（將異常 Pod 移出流量，待就緒後自動恢復），不會觸發容器重啟。
- 被否決：繼續保留 `initialDelaySeconds`（重複防禦、延遲上線、引起 HPA 採樣空窗）；移除 `startupProbe` 僅靠 `initialDelaySeconds`（開倒車，慢速啟動時易遭 liveness 誤殺 CrashLoop）。

## D15 手動一次性 Job 自帶 TTL、ConfigMap 掛 owner，定時回收的 stale-job-reaper 待准入強制就位後退役

- 狀態：已採用（2026-11-10）；`stale-job-reaper` 的移除待下列「退役條件」成立；條件 2 提到的 `job-force-sync-moj.yaml` 由 D45 移除，改由 CronJob 建立、有 owner
- 背景：`stale-job-reaper`（每小時的 CronJob，另有 ServiceAccount、Role、兩份 CiliumNetworkPolicy）存在，只因手動建立、沒有 owner 的一次性 Job 不帶 `ttlSecondsAfterFinished`，完成後 pod 物件釘住映像（2026-08-28 正式區磁碟滿載）。它守三件事：(a) 結束超過 48h 的無 owner Job；(b) active 超過 72h 且沒有 Ready pod 的無 owner Job（2026-09-23，兩支 Job 卡在 Init 8 天）；(c) 無 owner、無 Argo CD 追蹤、無 `managed-by`、沒有存活 workload 引用的 ConfigMap（Argo CD 孤兒警告）。CronJob 產生（含 `--from=cronjob`）的 Job 由 history limit 治理，不在範圍內，CronJob 不得同時帶 TTL 的規則（`check-cronjob-lifecycle-safety.py`）不變。
- 實況（2026-11-10）：staging 59 個、prod 50 個 Job 全部有 CronJob owner，無 owner 的 Job 與孤兒 ConfigMap 兩區皆為 0。Loki 可見窗口（2026-10-25 起）內，prod 的 reaper 零次刪除；staging 只有 2026-10-26 刪過 4 個手工 ConfigMap（`q05-revert`、`wec-*`），Job 零次。
- 決定：用官方機制，不靠輪詢補丁：
  1. 沒有 owner 的 Job 自帶 `ttlSecondsAfterFinished`，TTL controller 連 pod 一起刪。
  2. 配套 ConfigMap 的 `ownerReferences` 指向該 Job，Job 回收時 k8s GC 連帶刪除，Argo CD 也不算孤兒。
  3. 沒有 owner 的 Job 同時自帶 `activeDeadlineSeconds` 上限，卡在 Init 或拉不到映像的 Job 到期由 k8s 終止，TTL 再回收（2026-11-10 補）。這是安全網不是調校值：上限取 7 天，遠長於任何一次手動任務，進度是否正常仍由容器內判斷（如 golden eval 的 `--stall-seconds`）。
  4. 強制交給准入：cluster-deploy 以 ValidatingAdmissionPolicy 拒絕「沒有任何 `ownerReferences`，且缺 `ttlSecondsAfterFinished`（≤86400）或 `activeDeadlineSeconds`（≤604800）」的 Job（k8s 1.30 GA，叢集 v1.36）。任何 owner 都放行，CronJob 與 operator（如 CNPG）建的 Job 不受影響。做法見 [one-off-jobs.md](one-off-jobs.md)。
- 退役條件（全部成立才移除 `apps/base/stale-job-reaper/`，兩區 `network/` 的 `allow-stale-job-reaper-apiserver-cilium.yaml` 與其他引用一併清）：
  1. cluster-deploy 的 VAP 與 Binding 已在兩區 live，涵蓋 `chepb`、`chepb-staging`，並實測拒絕不帶 TTL 的無 owner Job。目前兩區都沒有任何 VAP。
  2. 會建無 owner Job 的腳本已帶上限：`run-golden-eval.sh`（摘掉 CronJob owner 後補 604800）、`job-force-sync-moj.yaml`（14400）。TTL 只在 Job 結束後才起算，管不到卡在 active 的 Job（reaper 的 b 項，歷史上發生過一次），所以 deadline 是 b 項的官方替代。
  3. cluster-deploy `check-containerd-prune-retention.py` 以 reaper 的 `STALE_THRESHOLD_SECONDS`（48h）當 containerd-image-prune 保留視窗的下限常數，要隨之更新。
- 取捨：(c) 沒有可行的准入規則（ConfigMap 太通用），退役後手工殘留的 ConfigMap 只剩 Argo CD 的 `orphanedResources` 警告可見，由人清；慣例（ConfigMap 掛 owner）已寫進 `run-golden-eval.sh`，不依賴 reaper。
- 被否決：把 reaper 的判準搬進別的 CronJob 或 controller（還是輪詢補丁）；現在就刪 reaper（准入未就位，會讓無 owner Job 回到無人治理）；只要求 TTL、卡住的 Job 靠人看告警（b 項沒有自動收斂，Job 卡住期間持續佔 quota）。
- 與先前「手動 Job 不掛 `activeDeadlineSeconds`」的關係：當時的問題是例行排程的短牆鐘上限被複製到一次性重抽任務，砍到進度正常的長跑。這裡的上限是 7 天的安全網，兩者不衝突。

## D16 前端 CSP 的 script-src 放行 `'wasm-unsafe-eval'`，兩區由守門釘成相同

- 狀態：已採用（2026-11-10）
- 背景：正式區有一類掃描 PDF（CCITT／JBIG2／JPX 影像）預覽整片空白，根因是前端沒給 pdf.js v6 的 `wasmUrl`；程式碼庫補上它之後，JPEG2000（OpenJPEG）、JBIG2、ICC 色彩（qcms）改由 worker 內 `WebAssembly.instantiate` 載入 `.wasm` 解碼，`.wasm` 由前端映像的 nginx 在同源 `/assets/pdfjs/<pdfjs-dist 版本>/` 下出貨。WebAssembly 的編譯與實例化受 CSP 的 `script-src` 管：沒有 `'wasm-unsafe-eval'`（或 `'unsafe-eval'`）就被擋。前端 CSP 原本的 `script-src` 只有 `'self'` 與兩個 inline 腳本的 hash，缺這個來源。
- 驗證（`curl` 與瀏覽器實測，不是規範推論）：
  1. 阻擋行為：在 Chromium 用 blob worker 呼叫 `WebAssembly.compile`（`worker-src 'self' blob:` 放行 blob worker，worker 繼承頁面的 CSP）。頁面帶與兩區線上相同的整份 CSP 時編譯成功；同一份 CSP 只拿掉 `'wasm-unsafe-eval'`，編譯丟 `CompileError`，訊息指出違反 `script-src`（`'unsafe-eval'` 不是允許來源）。所以缺這個來源時，pdf.js 的 wasm 解碼確實會被擋。
  2. 線上標頭：staging 與 prod 前端首頁的回應都只有一個 CSP 標頭，`script-src` 含 `'wasm-unsafe-eval'`，整份與 gateway 清單逐字相同。
  3. 資產可取：兩區 `/assets/pdfjs/<版本>/wasm/` 的 `openjpeg.wasm`、`jbig2.wasm`、`qcms_bg.wasm` 回 200 與 `application/wasm`，`iccs/` 下的描述檔回 200；不存在的路徑回真正的 404（nginx 對 `/assets/pdfjs/` 不走 SPA fallback，pdf.js 才不會把 `index.html` 當 wasm 解析）。
  4. 尚未驗證：用真實掃描 PDF 在 staging 或 prod 的瀏覽器裡走完整預覽（CSP 放行、資產取得、wasm 解碼合起來）。目前只分段驗過：阻擋行為與線上標頭、資產可取（上列 1–3），以及資產齊備時 wasm 解碼能渲染出內容（程式碼庫的 `loadPdfDocument.assets.xbrowser.test.tsx`，跑在沒有 gateway CSP 的 dev server 上）。
- 實況（2026-11-10 全庫掃 `Content-Security-Policy`／`script-src`）：前端 CSP 只有一層，就是 Gateway 的 `apps/overlays/<env>/gateway/httproute-frontend.yaml` 的 `ResponseHeaderModifier`（`add`）。程式碼庫映像內的 `frontend/nginx.conf` 只設 `Cache-Control`／`Pragma`／`Expires`，沒有 CSP，`index.html` 也沒有 `<meta http-equiv>` CSP，所以不會有第二個 CSP 與它取交集。API、Keycloak、`/basemap` 各有自己刻意不同的 CSP，不在範圍內。
- 決定：兩區前端 rule 的 `script-src` 加 `'wasm-unsafe-eval'`，其餘指令（`worker-src`、`connect-src`、兩個 hash……）逐字不變。它是 CSP 規範為 WebAssembly 設計的窄放寬，只放行 WebAssembly 編譯與實例化；JS 的 `eval()`、`new Function()`、字串版 `setTimeout` 仍被擋。
- 不放寬什麼：不加 `'unsafe-eval'`（連 JS 的動態求值一起放行，是整個 `script-src` 的缺口）；不放寬 `script-src` 的 `'unsafe-inline'`、不加外部來源；`worker-src` 不動（`'self' blob:` 本來就涵蓋 pdf.js 的 worker）。
- 守門：`ci/scripts/check-frontend-csp.py`（`run-deploy-gates.sh` 的 `Frontend CSP`）驗渲染結果：兩區 `script-src` 都含 `'wasm-unsafe-eval'`、整份 CSP 任何指令都不含 `'unsafe-eval'`、兩區逐指令相同、前端 rule 只送一個 CSP（多個 CSP 取交集，放寬一個不會生效）。找不到前端 rule 或 CSP 時失敗，不當成通過。
- 為什麼不收斂成單一來源：兩區的 HTTPRoute 本來就各寫一整份（名稱、namespace、`sectionName`、staging 才有 `hostnames`），CSP 只是其中一個字串；為它另起 Component 或 replacement，會把整份 gateway 清單的組成方式一起動掉。兩區相同改由守門強制，漂移會在 MR 就紅。
- 生效：staging 隨 `main` 生效；prod 追 `prod/v*`（D5），隨晉升生效。程式碼庫的 `wasmUrl` 映像與這筆 CSP 是兩個獨立的變更，要修好預覽兩者缺一不可：CSP 先到只是多放行一個來源，映像先到則掃描檔預覽仍空白。
- 被否決：`'unsafe-eval'`（見上）；`useWasm: false` 走 pdf.js 的 `*_nowasm_fallback.js`（較慢，且仍要經 `wasmUrl` 取檔，只是為了遷就 CSP 而放棄官方預設路徑）；為了 wasm 把 `script-src` 改成 `'self' 'strict-dynamic'` 之類的重寫（改動面遠超過一個來源，且需要 nonce 基礎設施）。

## D17 本庫的 git URL 每個環境只宣告一處，其餘由它灌入；叢集端承認什麼是跨倉契約

- 狀態：已採用（2026-11-10）
- 背景（2026-11-10 prod 事故）：`7a7fc38` 把 staging 專用的 `ssh://git@altssh.<舊託管 host>:443/…`（測試區出口不放行 port 22）寫進兩個環境共用的 `components/git-source`，經 `clusters/base` 的 replacements 灌進 `chepb-root`、兩個 ApplicationSet、兩個 Langfuse Application；AppProject `chepb` 的 `sourceRepos` 又手寫了同一個 URL。下一次 `promote-prod` 建出的 `prod/v0.60.0` 因此帶進 prod（`prod/v0.59.0` 沒有）。prod 叢集認得的是 `git@<舊託管 host>:…`，於是三處同時壞：
  1. repository Secret `repo-chepb-deploy` 的 `url` 是 `git@<舊託管 host>:…`，altssh 形式找不到憑證（`SSH agent requested but SSH_AUTH_SOCK not-specified`）；
  2. 平台層（cluster-deploy）管的 AppProject `default` 不認 altssh，`chepb-root`（屬 `default` project）`InvalidSpecError`；
  3. `chepb` 的 `sourceRepos` 在 v0.60.0 只剩 altssh，仍以 `git@<舊託管 host>:…` 運行的 `langfuse-prod-helm` 被拒。
  `chepb-root`、`chepb-apps-prod`、`chepb-infrastructure-prod`、`langfuse-prod-helm` 全壞；staging 沒事，因為它的 repository Secret 本來就是 altssh 形式。晉升的 59 項門禁全綠。
- 為什麼門禁沒攔到：
  - `check-argocd-appproject-allowlist.py` 讀**原始檔**。Application 與 AppProject 的 URL 都是同一個 replacement 灌進去的，原始檔裡兩邊必然一致，這道檢查在這種來源上只會綠。
  - 另外兩個承認 URL 的地方（repository Secret、AppProject `default`）和 host key 都不在本庫，門禁看不到叢集。
- 根因：一個值（託管形式）描述的是**另一個系統認得什麼**，卻寫在兩個環境共用的檔案裡；兩個環境的叢集認得的東西不同，共用一個值就必然有一邊錯。再加一個手寫的第二份（`sourceRepos`）。
- 決定：同一個事實只有一個來源，每個環境一份：
  1. 每個環境在 `clusters/<env>/git-source.yaml`（`local-config` ConfigMap，不輸出成叢集物件）宣告 `git-repo-url`，這是整個庫唯一寫出本庫 URL 的地方。staging 是 `ssh://git@altssh.<舊託管 host>:443/…`；prod 是 `git@<舊託管 host>:…`，與 prod 的 repository Secret 和 AppProject `default` 一致。
  2. `clusters/base` 對應欄位（`chepb-root`、兩個 ApplicationSet 的 `repoURL`，AppProject `chepb` 的 `sourceRepos.0`）一律留空字串，base 不寫任何託管形式；各環境的 Langfuse Application 同樣留空。
  3. `components/git-source` 只剩 replacements（消費端清單只寫一次），由環境 overlay 套用，把該環境的值灌進上述欄位。AppProject 的 `sourceRepos.0` 與同環境所有 `repoURL` 因此同值，是推導出來的，不是兩份。
  4. 新守門 `check-argocd-source-repos.py` 驗渲染結果：每個 `repoURL` 非空且被該環境渲染出的 AppProject 涵蓋；同一倉庫在一個環境內只有一種 URL 形式（含 AppProject 的列舉項）；本庫的倉庫路徑只准出現在各環境的 `git-source.yaml`。`check-argocd-appproject-allowlist.py` 不再檢查 repoURL（原始檔是空字串，檢查會變成空轉）。
- 驗證：prod 渲染結果與 `prod/v0.59.0` 逐位元組相同；staging 渲染結果與本次變更前的 `main` 逐位元組相同。
- 看不到的部分（跨倉契約的缺口）：下列三處決定 URL 能不能用，全在叢集或平台層，本庫的門禁讀不到，而且 prod 的 `argocd-self` 沒開 selfHeal，平台倉的 git 也不等於 live 狀態，所以就算讀得到平台倉也只是近似：
  - 本環境 repository Secret 的 `url`（Secret 不進 git，人在叢集端建立）；
  - AppProject `default` 的 `sourceRepos`（cluster-deploy）；
  - `argocd-ssh-known-hosts-cm` 的 host key（cluster-deploy）。
  本 MR 不在本庫手寫一份「平台承認哪些 URL」的常數：那份常數會與 cluster-deploy 分歧，正是這次事故的同一類缺陷。後續（各項都要動別的倉或 `ci/release/`，不在本 MR）：
  1. 方向是「租戶宣告需求，平台供給」：cluster-deploy 的門禁讀本庫的 `clusters/<env>/git-source.yaml`（它就是宣告，不必再寫一份），斷言自己的 AppProject `default` 與 known hosts 涵蓋它；更好的是 cluster-deploy 的 `default` 對本庫的那一項直接由這個檔案推導，而不是手寫。prod 讀的 ref 是最高版本的 `prod/v*` 與候選版本，不是 `main`。
  2. 晉升時的轉換守門：`promote-prod` 比對目前上線 tag 與候選版本的 `clusters/prod/git-source.yaml`，值不同就停下，除非人明確帶上一個記錄在案的 job 變數，表示叢集端已先認得新 URL。換 URL 本來就是兩階段變更（先讓叢集認得新的、舊的保留，再改這一個值，最後移舊，步驟見 [argocd-repository.md](argocd-repository.md)），這道守門把順序變成 CI 擋得住的事。
  3. 平台層之後若統一改走 altssh，只改 `clusters/prod/git-source.yaml` 那一個值（並依上面的順序）。
- 被否決：
  - base 保留一個預設 URL、prod 再用 patch 覆寫（base 仍寫著託管形式，兩個環境不對稱；JSON patch 的值要手寫，又多一個地方）；
  - 在本庫寫一份「各環境平台承認的來源」清單給門禁比對（手寫的第二份，與 cluster-deploy 分歧）；
  - 讓新門禁寫死「prod 必須是 `git@<舊託管 host>:…`」（把一次事故的答案當成規則；下次合法換 URL 時要改守門，而且守門的值也是第二份）；
  - 每個環境各抄一份 replacements 清單（消費端清單與環境無關，抄兩份必然分歧；環境只該提供值）。

## D18 晉升後 smoke test，退步自動回退；公網沒有版本訊號，所以固定等待後驗證

- 狀態：已採用（2026-11-12）。登入與檢索兩項檢查由 D20 取代；取捨中「自動回退不退資料庫 schema」的假設由 D40 更正；固定等待由 D41 取代；其餘仍有效。
- 背景：晉升的閘門都在建 tag 之前（契約實檢、container scan、MR 守門），建 tag 之後沒有任何東西驗證 prod 真的能用。能偵測壞掉的只有人事後發現；`check-staging-ready.sh` 擋的是 staging 的滾動更新，擋不到 prod 才有的問題（Keycloak、對外網域、上游服務）。
- 決定：`promote-prod` 在同一個 job 內，建 tag 與 Release 之後驗 prod 的對外網址：前端、登入（Keycloak 本地測試帳號）、一次檢索、一次公民問答。**回退只在「退步」時觸發**：同一項檢查在建 tag 之前通過、之後失敗；晉升前就失敗的項目標為既有故障，不回退（回退修不好 LLM 上游被封鎖或沒設帳號這類問題，只會把一次無辜的發版退掉）。回退直接呼叫既有的 `rollback-prod.sh`，行為與手動按沒有差別。放在同一個 job：`CI_JOB_TOKEN` 是按下 Run 的人（Maintainer），能建 protected tag；接在後面的自動 job 用的是 pipeline 建立者，建不了（同 `.promote-prod` 的註解）。
- 為什麼沒有「等到新版出現」：CI 在 pull 模式下沒有叢集存取，而 `/api/v1/health` 經公網一律 404（它未經認證就回 commit 與依賴狀態，2026-09-03 刻意擋掉）。為了驗證重開它，等於為了一個 CI 檢查放寬安全決定。所以改成固定等待（預設 7 分鐘，涵蓋 Argo CD 輪詢、同步、滾動更新）再在窗口內重試。
- 取捨：
  - 滾動更新卡住（新 pod 起不來、舊 pod 持續服務）時，smoke 驗到的是舊版而通過。這個缺口由晉升前的 `check-staging-ready.sh` 與 Argo CD 的 `Synced Healthy` 確認承擔；要根治需要應用端讓登入後的使用者讀得到 build commit（程式碼庫的變更，未做）。
  - 問答是一次真實的 LLM 請求。晉升頻率低，成本可接受；公民問答有 IP 限流（每分鐘 10 次），腳本遇 429 等 `Retry-After` 後重試一次。
  - 自動回退不退資料庫 schema。程式碼庫的 migration 一律 expand/contract（CI 擋），舊版程式碼能跑在新 schema 上；帶破壞性 migration 的晉升用 `SMOKE_AUTO_ROLLBACK=false`。
  - 需要一個專用的 prod 測試帳號與兩個 CI 變數（`SMOKE_USER`、`SMOKE_PASSWORD`）。沒設時 `login`、`retrieval` 失敗並被判為既有故障：不回退、job 以 exit 3 結束，不會悄悄略過。
- 被否決：
  - 獨立的 smoke job 接在 `promote-prod` 之後（`CI_JOB_TOKEN` 的身分不同，建不了 `prod/*` tag；且 job 之間也沒有 baseline 可比）；
  - 任何失敗都回退（晉升前就壞的東西會讓每次發版都被退掉，且回退修不好）；
  - 為取得版本訊號放寬 `/api/v1/health` 的公網路由，或讓 CI 取得叢集存取（違反 pull 模式與最小暴露）；
  - 用 `deploy_etag` 這類登入後端點的 ETag 變化當版本訊號（耦合無關功能的實作細節，資料變動也會讓它變）。
- 後續：版本訊號的缺口由 D19 補上；自動回退的目標在 D19 一併更正。

## D19 以登入後的 `X-Build-Commit` 確認新版接手；自動回退固定回到晉升前正在上線的那一版

- 狀態：已採用（2026-11-12）；補充 D18。第 1、2 點（`X-Build-Commit` 嚴格模式）由 D20 取代，第 3 點（自動回退回到晉升前的 tag）仍有效。
- 背景：D18 的 smoke test 在公網拿不到服務中的版本，只能固定等待，滾動更新卡住（舊 pod 持續服務）時會驗到舊版而通過。程式碼庫已讓 `GET /api/v1/auth/me` 對已登入者回應標頭 `X-Build-Commit`（`settings.build_commit`＝映像的 `GIT_COMMIT` build-arg，短 SHA；backend 映像 label `org.opencontainers.image.revision` 是同一次建置寫入的完整 SHA）。公網 `/api/v1/health` 維持 404。
- 決定：
  1. baseline 對「晉升前」的映像要求標頭等於它自己的 revision；通過才算該映像支援（嚴格模式）。嚴格模式下，晉升後 `version` 檢查要求標頭是這次 backend 映像的 revision（前綴相符），窗口內等不到就判退步並回退。映像的預期 revision 讀自 prod overlay 所引用映像的 OCI label（`ci/scripts/_app_contract.py`），不手寫、不讀程式碼庫。
  2. 基準不支援（第一次含此標頭的晉升）、讀不到映像 revision、或 backend 映像沒換：退回 D18 的固定等待。不需要 CI 變數或人工切換，第二次晉升起自動嚴格。
  3. 自動回退改用 `rollback-prod.sh <晉升前的 tag>`。`prod_tags.py rollback` 預設選的是「目前內容所屬晉升」的前一次晉升；手動回退過再晉升時（v0.4.0 壞、手動回退成 v0.4.1＝v0.3.0 的內容、再晉升 v0.5.0），它是 v0.4.0，也就是當初被退掉的壞版本。D18 的自動回退沒有考慮這個情況，是缺陷，本次更正。手動按 `rollback-prod` 的預設行為不變（`--to` 是新增的可選參數）。
- 取捨：
  - 標頭只有 backend 映像有；其他元件的滾動更新仍靠固定等待。
  - 比對用前綴相符：標頭是短 SHA（`CI_COMMIT_SHORT_SHA`），不採信短於 7 碼的值。
  - 嚴格模式的窗口較長（25 分鐘）：backend 有 migration 時滾動更新可能比固定的 15 分鐘久；等不到才判退步。
- 被否決：在 CI 加變數讓人切換嚴格模式（會忘記切，且基準本身就能證明映像是否支援）；把標頭放進 `/auth/me` 回應本文（動 OpenAPI 與前端產生的型別）；重開公網 `/api/v1/health`。

## D20 smoke test 只驗不需帳號的公開端點：不登入、不驗檢索、不讀版本訊號

- 狀態：已採用（2026-11-12）；取代 D18 的 `login`、`retrieval` 檢查與 D19 的 `X-Build-Commit` 嚴格模式。「新版接手只靠固定等待」由 D41 取代
- 背景：D18 要一個 prod 專用測試帳號與 `SMOKE_USER`、`SMOKE_PASSWORD` 兩個 CI 變數。帳號與變數從未建立，也決定不會建立。結果是 `login`、`retrieval` 每次晉升前後都失敗，被判為既有故障，`promote-prod` 每次以 exit 3 結束、pipeline 標「有警告」（prod/v0.90.0 的晉升即如此）。`version` 的訊號是登入後 `/api/v1/auth/me` 的 `X-Build-Commit`，沒登入也讀不到。三項檢查永遠失敗，既驗不到東西，也因為 baseline 同樣失敗而永遠不可能判成退步。
- 決定：移除 `login`、`retrieval`、`version` 三項檢查與只為它們存在的程式（登入表單解析、cookie、`revision` 與 `supports-version` 子命令、嚴格模式及其窗口變數 `SMOKE_STRICT_*`、`SMOKE_USER`、`SMOKE_PASSWORD`、`SMOKE_DEPT_CODE`、`SMOKE_RETRIEVAL_QUERY`）。smoke test 只驗 `frontend` 與 `qa`，兩者都是公開端點。新版接手只靠固定等待。其餘不變：退步才回退、既有故障不回退、exit 3 保留給 `qa` 這類晉升前就壞的項目。
- 取捨：
  - 晉升後不再驗登入流程（Keycloak、對外網域）與知識庫檢索，這兩項壞了只能靠使用者回報；`qa` 走完整的檢索與生成，能抓到後端整體不可用，抓不到只有登入壞掉的情況。
  - 回到 D18 當初的缺口：backend 滾動更新卡住（舊 pod 持續服務）時 smoke 驗到的是舊版而通過，由晉升前的 `check-staging-ready.sh` 與 Argo CD 的 `Synced Healthy` 承擔。
  - 程式碼庫已輸出的 `X-Build-Commit` 標頭保留不動（無害），本庫不再讀它。
- 被否決：
  - 沒設帳號就跳過這三項（靜默跳過與「帳號被鎖、登入真的壞了」無法區分，且留下永遠不會跑到的程式）；
  - 檢查留著、把失敗改成不影響 exit code（pipeline 的警告變成常態，之後真的有既有故障時也沒人看）；
  - 為取得版本訊號重開公網 `/api/v1/health`（理由同 D18）。

## D21 本庫由 GitHub 託管，CI 與晉升改用 GitHub Actions

- 狀態：已採用（2026-12-02）；取代 D2、D6 中與託管平台綁定的機制（權限、手動 job、受保護的 tag 與 environment、Release），其餘決定不變。第 3 點「建 `prod/*` tag 只有 CI App 做得到」、第 4 點（晉升 PR）、第 5 點（權杖）由 D22 取代；第 7 點的守門由 D44 移除
- 背景：本庫與程式碼庫改由 GitHub 託管，映像改放 ghcr.io。原本的 CI 用的是原託管平台的 pipeline、job token、push option 與 protected 設定，全部要換成 GitHub 的對應物；且倉庫公開，workflow 的權限要比私有倉庫收得更緊。
- 決定：
  1. **CI**：`.github/workflows/`。`ci` 在 PR 與 `main` 驗證清單，工具以釘 digest 的映像執行（`ci/tool-images.env`）；`ci-ok` 是匯總，ruleset 的必要檢查只設它。`audit` 每週重掃已部署的映像。
  2. **只剩一個平台，不留平台中性的抽象**：腳本直接用 `gh` 與 GitHub 的環境變數，不為了「可搬回去」保留 adapter 或舊 registry 的繞路。
  3. **誰能晉升**：`promote-prod`、`rollback-prod` 只能手動、只能從 `main`、執行者限擁有者或 `PROMOTERS`、綁 environment `production`（required reviewers）；建 `prod/*` tag 只有 CI App 的權杖做得到（tag ruleset）。D2「隔離由 tag tracking 與 tag 保護成立」不變，只是保護機制換成 ruleset。
  4. **晉升 PR**：用 CI App 的權杖開、設 squash auto-merge；PR 合併的判準是 PR 狀態，tag 建在 GitHub 回報的合併 commit。ruleset 不要求「分支需為最新」，Image Updater 推 `main` 不會打斷 auto-merge。
  5. **權杖**：寫入一律用 CI App 的權杖（`GITHUB_TOKEN` 推的 commit、tag、PR 不會觸發其他 workflow）；App 權杖一小時過期，晉升的每個階段各換一次。`GITHUB_TOKEN` 維持唯讀。
  6. **公開倉庫的防護**：不用 `pull_request_target`；用到 secrets 或寫入的 workflow 不接受 fork 的 PR；artifact 不放 SBOM 與掃描豁免檔。
  7. 本次遷移同時把 D2、D6、D9、D17 內的舊平台名稱與網址改寫成中性說法（只改字，不改決定的內容），因為 repo 內不再留舊平台的字樣（`ci/scripts/check-no-legacy-platform.py`）。
- 取捨：
  - 晉升多了 environment 的核准點擊；換來 `prod` 的觸發權不再只靠「誰能 push `main`」。D1 的「不設人工核准」指的是映像內容不經人看過，不是不確認「現在要不要發」。
  - 公開倉庫的 run log 任何人可讀：container scan 失敗時 CVE 清單會公開。
  - dry-run 會真的開一個 draft PR 並跑 `ci`，結束後關閉；比只印計畫的 dry-run 更貼近真實流程，多花一次 `ci`。
- 被否決：
  - 用個人 PAT 取代 CI App 寫回（綁個人、離職即失效、權限過大）；
  - 沿用平台中性的 `scripts/ci/lib/` 式分層（本庫只在一個平台上跑，分層只增加間接層）；
  - 用 `GITHUB_TOKEN` 寫回並以 `workflow_run` 補觸發 `ci`（多一層觸發鏈，晉升 PR 的必要檢查仍然不會自動出現）。

## D22 CI 收斂到只需要 `GHCR_TOKEN`：不用 GitHub App，機密改手動封裝，晉升直接推 `main`

- 狀態：已採用（2026-12-02）；取代 D21 的第 3 點「建 `prod/*` tag 只有 CI App 做得到」、第 4 點（晉升 PR）、第 5 點（權杖），以及 D1 的第 2、3 點（晉升時掃描、分支 pipeline）；第 4 點與取捨提到的程式碼庫 `build`，現在是程式碼庫 `main` 上 `ci` run 內的 `build / …` job 群，由 D25 補充；取捨中 Renovate platformAutomerge 一句由 D30 取代
- 背景：D21 的設計靠一個 GitHub App（App 設定、private key、兩個 secrets、兩個 ruleset 的繞過清單）、`SOPS_AGE_KEY`、`SEALED_SECRETS_CERT_PROD`、`APP_REPO_TOKEN`，另加 `GHCR_TOKEN`。方針是走主流、最小化，不依賴 GitHub App、組織 owner 設定或一堆自訂 secrets（程式碼庫的 autofix 也因為需要 App 而整個移除）。逐一核對各項實際用途：
  - CI App：只為了「推出去的東西要能觸發 `ci`」——開晉升 PR、設 auto-merge、建 tag、推機密封裝的 commit。
  - `SOPS_AGE_KEY`、`SEALED_SECRETS_CERT_PROD`：只給 `reseal-secrets`。機密很少改，卻要把 age 私鑰放進 CI。
  - `APP_REPO_TOKEN`：只為了晉升時讀程式碼庫（私有）的掃描豁免檔，重跑一次程式碼庫 `build` 已對同一組映像跑過的 container scan。
  - `GHCR_TOKEN`：映像是私有的，部署倉在個人帳號，`GITHUB_TOKEN` 讀不到別的倉庫的套件，沒有更簡單的取得方式，保留。
- 決定：
  1. **不用 GitHub App**，只用內建 `GITHUB_TOKEN`；需要寫入的兩個 job（`promote-prod`、`rollback-prod`）以 `permissions: contents: write` 提升，其餘 workflow 維持唯讀。
  2. **機密重新封裝改手動**：移除 `reseal-secrets` workflow 與 `ci/release/reseal-app-secret-commit.sh`，只留本機的 `scripts/ops/reseal-secrets.sh <env>`（[reseal-prod-secret.md](reseal-prod-secret.md)）。age 私鑰與 prod 的公鑰憑證不再進 CI。
  3. **晉升直接推 `main`，不開 PR**：job 內以最新的 `main` 為底做出晉升 commit，在這個 commit 上跑 `validate-kustomize.sh` 與 `run-deploy-gates.sh`，通過後把 commit 與 `prod/vX.Y.Z` 用一次 atomic push 推出；`main` 在驗證期間前進就從新的 `main` 重做並重新驗證（最多 3 次）。`GITHUB_TOKEN` 推的 commit 與 tag 不會觸發其他 workflow，所以驗證必須在 job 內、推送之前做；dry-run 做完同樣的驗證，印出將推送的 diff 與將建的 tag，以 `git push --dry-run` 確認權杖推得了，但不推送。
  4. **晉升時不再 container scan，也不再需要 `APP_REPO_TOKEN`**。掃描把關在別處（[promote-prod.md](promote-prod.md)「掃描把關在哪裡」）：程式碼庫 `build` 對每個新映像掃，本庫 `audit` 重掃叢集在跑的其餘映像，`ci` 掃清單設定。
  5. 人的把關不變：environment `production` 的 required reviewers，加上 `PROMOTERS`／擁有者的 actor 限制。
  6. Actions 的 secrets 只剩 `GHCR_TOKEN`。
- 取捨：
  - **`main` 不能設「必須經 PR」或「必要檢查」的 ruleset**：晉升與 Image Updater 都是直接推送 `main`，`GITHUB_TOKEN` 無法列入 ruleset 的繞過清單。`main` 上的壞清單由 PR 的 `ci`（人合併前看）與晉升前 job 內的驗證擋下，不是由平台強制。Renovate 的 platformAutomerge 也因此沒有 `ci-ok` 把關（[github-settings.md](github-settings.md)）。
  - **`prod/*` tag 不再限制建立身分**（ruleset 只剩禁止更新與刪除）：有本庫寫入權的人，或 staging 的 deploy key，都能直接推 `prod/v*` tag 讓 prod 換版。reviewers 與 `PROMOTERS` 只擋 workflow，擋不了直接推 tag；保護依賴「寫入權只給信任的人」（個人帳號的倉庫只有擁有者與被加入的協作者，deploy key 只在 staging 叢集）。D2 的「deploy key 不能建 prod tag」不再成立。
  - **晉升 commit 的驗證只有建置與部署門禁**，不含 kubeconform、kube-linter、trivy config、promtool：它們已在同一次 run 前一個 job 的 `ci` 對同一個 base 跑過，晉升 commit 只多 prod overlay 的 `images:` 與版本標籤。base 在這段時間前進的話，推送被拒、重做時整輪重新驗證。
  - **晉升時不再重掃**：晉升前才揭露的 CVE 不會擋下晉升，靠程式碼庫 build 的掃描與人在晉升前看一眼程式碼庫的 `build`。`audit` 的清單排除自建五張（它們過去由晉升時重掃），所以這五張在 build 之後沒有定期重掃。
  - **機密變更不再自動封裝**：只改 `.env.<env>.enc` 而忘了重新封裝時，SealedSecret 仍是舊值；沒有守門比對兩者（`check-sealedsecret-encrypteddata.py` 只驗密文格式），靠提交前看 diff。
  - 晉升 commit 不跑 `ci`，所以 GitHub 上沒有它的檢查紀錄；驗證的證據在 `promote-prod` run 的 log。
- 被否決：
  - 用 fine-grained 或 classic PAT 取代 App 寫回（綁個人、會過期、權限過大，且仍是一個自訂 secret）；
  - 保留 `reseal-secrets`，改以 `GITHUB_TOKEN` 推（age 私鑰仍要進 CI，封裝結果也不會觸發 `ci`）；
  - 晉升維持 PR 流程，再以 `workflow_run` 或另一個 workflow 補觸發 `ci`（多一層觸發鏈，晉升 PR 的必要檢查仍不會自動出現）；
  - 保留晉升時的 container scan，改以 `GITHUB_TOKEN` 讀豁免檔（`GITHUB_TOKEN` 讀不到另一個倉庫的私有內容，仍需要 PAT）。

## D23 `automerge` 標籤補上實際的合併 job

- 狀態：已採用（2026-12-03）
- 背景：`AGENTS.md` 早就寫著「PR 帶 automerge 標籤，CI 全綠後自動 squash 合併」，但 `ci.yml` 裡沒有任何 job 認這個標籤——純粹是個手貼的標記，不會真的自動合併。PR #17、#18、#19 都是 `ci-ok` 早就全綠卻一直卡在 `OPEN`，最後都靠手動 `gh pr merge`。
- 決定：照 `envcite-deploy` 已驗證在用的寫法補上同名 `automerge` job：只在 PR 帶 `automerge` 標籤、且 `needs: [ci-ok]` 全綠時跑；只用內建 `GITHUB_TOKEN`（`contents`／`pull-requests: write`），不加額外 secret；`gh pr merge --squash --match-head-commit "$SHA"` 避免合併到跟審核時不同的 commit；bot 合併不會觸發「自動刪除已合併分支」，改走 `gh api -X DELETE` 刪遠端分支。改 `.github/workflows/` 的 PR 依本庫既有慣例不帶這個標籤、手動合併，這個 job 不會對它們動作。
- 取捨：
  - **沒有照搬 envcite 的「合併後補跑一次 main」那一步**：envcite 的 `ci.yml` 有 `push: branches: [main]` + `workflow_dispatch:`，合併後想重跑一次 staging 冒煙，bot 合併不發 `push` 事件才需要手動 `workflow_dispatch` 補跑。本庫 `ci.yml` 檔頭本來就寫明「只在 PR 跑，合併後不重跑」，這一步的前提不成立，硬搬過來反而會因為本庫 `ci.yml` 沒有 `workflow_dispatch` trigger 而以 422 失敗——PR #21 是這個 job 上線後第一次實戰，正好撞上這個問題：合併本身成功了，但 `bash -e` 讓整個 job 在補跑失敗後立刻中止，連後面刪分支那一步都沒跑到，留了一條已合併卻沒清掉的分支，發現後手動補刪。第二個 PR（#22）拿掉這一步後修正。
  - **`automerge` 讓 `promote-prod` 啟動失敗（2026-12-05 dry-run 發現）**：`promote-prod` 以 `workflow_call` 呼叫 `ci.yml`，頂層只給 `contents: read`；`ci.yml` 新增的 `automerge` job 要 `contents`／`pull-requests: write`，reusable workflow 的權限是啟動時靜態檢查，呼叫端沒給就整個 `startup_failure`，連 `if` 擋掉的 job 都算。12-02 之後的每次 `promote-prod`（含 dry-run）都起不來，沒有任何晉升被擋到，是因為這段時間沒人按。修法：`promote-prod` 的 `ci` job 明列這兩個權限，只為過檢查；`automerge` 只在 `pull_request` 事件動作，從 `workflow_dispatch` 呼叫不會跑。以後 `ci.yml` 新增要更高權限的 job，同一處要跟著改。
  - 標籤是意圖記號、不是授權閘：本庫不設必要檢查、不用 branch protection（見 `docs/github-settings.md`），`main` 本就能被任何有寫入權的人直接推。
- 被否決：
  - 幫本庫 `ci.yml` 補一個 `workflow_dispatch:` trigger 來讓「補跑 main」這一步能跑——這會跟檔頭「只在 PR 跑、合併後不重跑」的既有設計相牴觸，問題不在缺 trigger，而在這一步本身對本庫就是多餘的。

## D24 prod 晉升引擎維持自建，不遷 Kargo；只補實際缺口

- 狀態：已採用（2026-12-09 定案；2026-12-04 提議）
- 背景：專案原則是走主流、不重複造輪子。現行晉升引擎（`ci/release/` 約 1,180 行，加兩個 workflow 約 180 行）是否該換成主流的晉升工具 Kargo，值得一次評估。下表是盤點：

  | 部分 | 規模 | 是別人已解決的通用問題？ |
  |------|------|--------------------------|
  | digest 釘版（`promote-images.py`、`ci/scripts/_registry.py`） | 144＋178 行 | 是（取 digest）；但 `_registry.py` 也服務契約實檢與其他守門 |
  | 版號與 tag（`prod_tags.py`） | 147 行 | 否：minor＋1、回退 patch＋1、tag 不移動不刪除是本專案的規則 |
  | 晉升 commit、atomic push 與重試（`prepare-`、`publish-prod-promotion.sh`） | 58＋160 行 | 一半是（commit＋tag＋push），一半否（欄位型態提醒、部署門禁） |
  | smoke test 與自動回退（`verify-prod-promotion.sh`、`smoke_prod.py`、`rollback-prod.sh`） | 140＋384＋52 行 | 否：AG-UI 問答檢查與「退步」判定是本專案的 |
  | git 推送憑證（`ci-git-auth.sh`） | 24 行 | 是 |

  已經用原生功能、不算造輪子的部分：Argo CD semver tag tracking（D5）、GitHub environment 與 required reviewers、Release、Image Updater。
- 查證（官方文件，來源列在文末）：
  - Kargo 能做：`git-tag`＋`git-push` 建 tag（tag 已存在即失敗）、`git-open-pr`、`wait-for-approval`、以 Argo Rollouts 的 `AnalysisTemplate`／`AnalysisRun` 做驗證、`autoRollback`（`onVerification` 預設 `Failed`，`onPromotion` 預設不回退）、`argocd-update`（等 Application 同步到指定 revision）。
  - Kargo 需要：cert-manager（預設安裝）、controller、CRD 與 ClusterRole；要用驗證功能就要在叢集裝 Argo Rollouts；每個被它改的 Argo CD Application 要加 `kargo.akuity.io/authorized-stage` 註記；`argocd-update` 只在 `updateTargetRevision: true` 時才改 Application 的 `targetRevision`。
  - Kargo 的 git 憑證是叢集內的 Secret，型態只有 PAT（username／password）或 GitHub App；SSH 私鑰在棄用表列為 v2.0.0 移除（v2.0.0 尚未發布，現行為 v1.12.x，Apache-2.0，每季一個 minor，v1.9 到 v1.12 同時有修補版）。staging 的 Image Updater 用的 deploy key 因此帶不過去。
  - GitHub environment 的 `can_admins_bypass`：admin 可在 job 處於 pending 時另外按「強制通過」，與 required reviewers 的核准是兩個動作，不會自動略過核准。
- 與現行設計的衝突：
  - **D22 的前提**：D22 否決 PAT 與 GitHub App、CI 只用 `GITHUB_TOKEN`。現行引擎是在這個前提下長出來的，不是沒注意到主流工具。Kargo 的寫回憑證只剩 PAT 或 App，採用等於推翻 D22、回到 D21 的 App 設計。「不造輪子」與「不加 secret」在這裡只能選一個。
  - **平台邊界**（推論）：cert-manager、CRD、ClusterRole 屬叢集範圍的共用物件，依本庫職責邊界放在 `cluster-deploy`，不是本庫能裝的；Kargo 與 Argo Rollouts 要先在平台倉安裝並放行 AppProject 的資源種類。
  - **專屬部分不會消失**（推測，依行數粗估）：smoke、自動回退的判定、版本標籤、欄位型態提醒、契約實檢與部署門禁都要改寫成 Kargo 的 step 或 `AnalysisTemplate` 並重新驗證；能刪的主要是 digest 釘版、atomic push 與 git 憑證，約四分之一（`promote-images.py`、`publish-prod-promotion.sh`、`ci-git-auth.sh` 共 328 行，佔 1,352 行）。
- 可得的好處（官方文件）：晉升經 PR（補上「晉升直推 `main`」的缺口，且 PAT 或 App 推的 PR 會觸發 `ci`）；`argocd-update` 等 Application 實際同步到指定 revision，可取代 D18 的固定等待；`autoRollback` 內建。
- 選項比較：

  | | A 維持現狀、補實際缺口 | B 只換最像輪子的幾段 | C Kargo 全面遷移 |
  |--|--|--|--|
  | 新增叢集元件 | 無 | 無 | Kargo、cert-manager（若未裝）、Argo Rollouts（用驗證時） |
  | 新增憑證 | 無 | 無 | PAT 或 GitHub App（推翻 D22） |
  | 程式量 | 不變 | 約少 100～200 行（粗估；digest 解析改用現成 CLI） | 約少四分之一，其餘改寫 |
  | prod 風險 | 無 | 低 | 高：改 prod 上線路徑，需雙軌 |
  | 補上「直推 `main`」缺口 | 否（接受 D22 取捨） | 否 | 是 |
  | 取代固定等待 | 否 | 否 | 是 |
  | 回頭路 | — | 容易 | 可行：prod 追 `prod/v*` tag 且 tag 不刪，停用 Kargo Stage、重新啟用 `promote-prod` 即可 |

- 決定（建議）：**選 A，不遷 Kargo。**
  - 擋路的是 D22，不是缺工具；未放寬 D22 就沒有可行的寫回憑證。
  - 專屬部分占多數，換引擎只是搬家，不是變少。
  - 規模是兩個環境、一個租戶、一位晉升者，Kargo 擅長的多階段、多團隊編排用不太到。
  - B 的收益小：`_registry.py` 另有其他用途，只換 digest 解析省不了多少，且要驗證現成 CLI 在 CI 的工具映像內可用，目前沒有足夠收益，暫不做。
- 重新評估的條件：D22 放寬（允許 GitHub App）；環境多於兩個、或多個租戶要共用晉升流程；Kargo v2 穩定且 GitHub App 憑證流程簡單；晉升腳本的維護成本明顯上升。
- 本次已做的修正：`production` environment 原本**沒有** required reviewers（與 [github-settings.md](github-settings.md) 不符，晉升不會停下來等核准）。2026-12-04 以 API 補上，審核人是倉庫擁有者；`prevent_self_review` 關閉（唯一晉升者，開了就無法核准自己觸發的 run）。`can_admins_bypass` 維持預設的 `true`（依上面的官方文件，它只多一個明確的「強制通過」動作，對只有一位 admin 的倉庫沒有額外權力；要拿掉這個按鈕就關掉）。
- 若日後遷移：
  1. 先決：決議放寬 D22；平台倉安裝 Kargo（要驗證功能則含 Argo Rollouts）並放行 AppProject；建只對本庫有 contents 與 pull-requests 寫入的 GitHub App。
  2. 影子期：Kargo 的 prod Stage 只做到 `git-push` 到專用分支、不 `argocd-update`，與 `promote-prod` 的結果逐位元組比對 `images:`，確認一致再切。
  3. 切換：Application 加 `authorized-stage`；`promote-prod`、`rollback-prod` 保留但停用；Kargo 建的 tag 必須是 `prod/vX.Y.Z`，版號仍由 `prod_tags.py` 從 git 上的 tag 算。
  4. 回退：停用 Kargo Stage、重新啟用兩個 workflow；tag 不移動不刪除，所以回頭不會有版號衝突。
- 未驗證（以上凡標「推論」「推測」「粗估」的，加上這些）：
  - Application 是 `targetRevision: v*`＋`tagPrefix: prod/`（D5）時，Kargo 的 `argocd-update` 怎麼運作；
  - `chepb-root` 是 app-of-apps 且 `prune: true`，會不會把 Kargo 改的欄位蓋回去；
  - 兩個叢集是否已有 cert-manager、Argo Rollouts，以及 Argo CD 與 Kargo 的版本相容性；
  - Kargo 的叢集資源占用（沒找到官方數字）；
  - Kargo `git-push` 對 tag 與分支的原子性與衝突重試（文件只說 tag 已存在即失敗）；
  - `can_admins_bypass` 的行為是讀官方文件，沒有在本庫實測；
  - SSH 在 Kargo v1.12 的支援程度（棄用表只說 v2.0.0 移除）。
- 被否決：現在就遷 Kargo；為了晉升 PR 化而回到 D21 的 GitHub App（D22 的否決理由仍在，也沒有新事實推翻）。
- 來源：
  - Kargo：[argocd-update](https://github.com/akuity/kargo/blob/main/docs/docs/50-user-guide/60-reference-docs/30-promotion-steps/argocd-update.md)、[git-push](https://github.com/akuity/kargo/blob/main/docs/docs/50-user-guide/60-reference-docs/30-promotion-steps/git-push.md)、[安裝前置](https://github.com/akuity/kargo/blob/main/docs/docs/40-operator-guide/10-basic-installation.md)、[憑證 Secret](https://github.com/akuity/kargo/blob/main/docs/docs/40-operator-guide/40-security/40-managing-secrets.md)、[棄用表](https://github.com/akuity/kargo/blob/main/docs/docs/80-release-notes/100-deprecations.md)、[autoRollback](https://github.com/akuity/kargo/blob/main/docs/docs/50-user-guide/20-how-to-guides/20-working-with-projects.md)
  - Argo CD：[tracking strategies](https://argo-cd.readthedocs.io/en/stable/user-guide/tracking_strategies/)
  - GitHub：[Deployments and environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)

## D25 staging 只上線 ci 與掃描都通過的 main：app 倉 build 接在 ci 之後、映像掃過才加 tag，本庫不另設閘門

- 狀態：已採用（2026-12-04）；補充 D6（staging 自動上線的條件）與 D22 第 4 點（程式碼庫 `build` 的位置，以及掃描在發布之前）；取捨中的「kc 不在掃過才發布內」由 D26 取代
- 背景：程式碼庫（`KMENV/chepb-env-ai`）原本在 `main` push 時，`ci` 與 `build` 兩個 workflow 並行，`build` 不看 `ci` 的結果就把帶 tag 的映像推上 ghcr.io，掃描又在推送之後。Image Updater（`clusters/staging/image-updater.yaml`）看到 registry 上最新的 tag 就寫回 staging overlay，Argo CD 同步，所以 `main` 上 `ci` 紅燈的 commit 也會上線 staging。Image Updater 只看得到 registry，看不到任何 CI 結果。
- 決定：閘門放在映像進 registry 之前，由程式碼庫負責，本庫不加任何東西：
  1. 程式碼庫 `ci.yml` 在 `main` push 時，`ci-ok` 通過後才以 reusable workflow 呼叫 `build`（`needs: ci-ok`、`if: github.event_name == 'push'`）。`build.yml` 不再有 `push` 觸發，只剩 `pull_request`（只建不推）、`schedule`（每週日 18:00 UTC 重建 base 映像）、`workflow_dispatch`（手動）與 `workflow_call`。
  2. 自建五張映像「掃過才發布」：`build-*` 在非 PR 時以 digest 推（`push-by-digest`，沒有 tag），`verify-deploy-contract-label` 與 `container-scan` 對 `<repo>@sha256:…` 驗證與掃描，都過了 `publish` job 才用 `docker buildx imagetools create` 加內容 tag。Image Updater 的 `allowTags` 只認內容 tag，所以沒有 tag 的映像它看不到；掃描或契約不過的映像不會上線，下次因 tag 不存在而重建。
  3. 結果：registry 上新出現的內容 tag，來自 `ci` 全綠、且掃描與契約實檢都過的 `main` commit（例外見下），staging 只會收到這些。`main` 上的 `build` 不再是獨立的 workflow run，而是 `ci` run 裡名為 `build / …` 的 job 群（含 `publish`、`container-scan`、`verify-deploy-contract-label`、`build-ok`）。
  4. 本庫的 Image Updater 設定與 `promote-prod` 都不改；晉升前人要看的那一眼，改成程式碼庫 `main` 最新的 `ci` run 全綠（[promote-prod.md](promote-prod.md)）。
- 取捨：
  - **`main` 的發布變成依序**：`main` 的 `ci` 有 concurrency group（`ci-<ref>`，不取消進行中的 run），同組只保留一個排隊中的 run。排隊中的中間 commit 可能被較新的取代而不建映像；Image Updater 只要最新的，所以無妨。
  - **staging 上線延遲變長**：從並行變成串接，再加上掃描排在發布之前，延遲＝`ci` 時間＋建置時間＋掃描時間（大映像約 20 分鐘；掃描必須循序，trivy 的 cache 同時只允許一個 process）。
  - **kc 與 base 映像不在「掃過才發布」內**：kc 的 tag 是固定的版本號、Image Updater 以 `digest` 策略追它；base 映像鏈由 content hash 決定 tag，兩者原本就不經 `container-scan`。
  - **沒有 tag 的 digest 會留在 registry**：掃描不過的映像只是沒有 tag 的 manifest，不會被 Image Updater 看到；清理交給 GHCR 的保留政策，不另做。
- 例外（不經 `ci` 閘門）：每週排程的 base 重建與手動觸發的 `build` 仍會推映像。base 的 digest 折進 backend、embedding 的內容 tag，所以會產生新 tag；程式碼是 `main` 當下的 HEAD，但這兩種觸發不等 `ci`，不保證它已綠。接受這個缺口：base 重建的目的是刷新 OS 套件，手動觸發由人決定。
- 被否決：
  - 以 `workflow_run` 串接 `ci` 與 `build`：D21、D22 已否決同類的多一層觸發鏈；且 `workflow_run` 事件的 `GITHUB_SHA` 是預設分支最新的 commit（[GitHub 文件](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)），不是被 `ci` 驗證的那個 commit，要另外從事件內容取回。
  - 在本庫或 Image Updater 端加閘門：Image Updater 看不到 CI 結果，得靠 `ci` 通過後補打 tag 或重新標記、讓它改追那個 tag；多一個會移動的 tag 與一個重新標記步驟，比把建置接在 `ci` 後面更重。
  - 先推帶 tag 的映像、事後以規則擋：映像已在 registry，Image Updater 取最新的，擋不住。改成先推沒有 tag 的 digest、掃過才加 tag，閘門就在 Image Updater 看得到映像之前。

## D26 Keycloak 映像也先掃再發布

- 狀態：已採用（2026-12-04）；取代 D25 取捨中的「kc 不在掃過才發布內」，其餘不變
- 背景：D25 把 kc 排除在外，理由是它的 tag 是固定版本號、Image Updater 以 `digest` 策略追它。但正因為追 digest，程式碼庫的 `build-kc` 一把映像推上去，staging 就換成它——不看 `ci`，也沒有掃描；而 kc 是認證元件，風險比多數映像高。動到 `services/keycloak` 的頻率低，所以這個缺口很少被碰到，不代表不存在。
- 決定：程式碼庫的 `build-kc` 改成與其他自建映像一致：以 digest 推（沒有 tag）、`container-scan` 掃那個 digest、`publish` 才把固定 tag（`kc:<Keycloak 版本>-events-<外掛版本>`）移到它。本庫的 Image Updater 設定與 `promote-prod` 都不改：`digest` 策略追的本來就是 tag 指向的 digest，tag 沒移動之前 staging 不會換。沒動 `services/keycloak` 的 commit 不建、不掃、不動 tag。
- 取捨：
  - 現行的 kc 映像從未被 `container-scan` 掃過。下一次動 `services/keycloak` 時若過不了 CVE gate，`main` 的 `ci` 紅燈、`publish` 不跑、固定 tag 不動（staging 維持舊 kc）；處理方式是升版或在程式碼庫加豁免，豁免與治理仍都在程式碼庫。
  - kc 仍留在本庫 `audit` 的重掃清單內（`ci/scripts/list-deployed-images.sh`）：build 時的掃描只發生一次，之後新揭露的 CVE 靠每週重掃發現。
- 被否決：維持 kc 例外、只靠 `audit` 事後發現——認證元件不該先上線再掃；為 kc 另設內容 tag——tag 與 Keycloak 版本的對應是部署時要看的資訊，改成內容定址要連 `clusters/staging/image-updater.yaml` 與晉升流程一併改，只為了這一個映像不值得。

## D27 Keycloak 升 26.8：Admin API 受眾檢查的過渡

- 狀態：已採用（2026-12-04，同日兩度修正：撤回受眾檢查旗標；手動補 scope 改為 seed Job 自動補，見下）；staging 先行，prod 於晉升 kc 時另做
- 背景：程式碼庫的 kc 映像因 CVE gate 擋下（D26），只能從 26.7.5 升到 26.8.2。26.8.2 的 Admin REST API 改為驗證 token 受眾：token 必須帶 `kc-admin-api` scope 才收，否則 401。升版時 Keycloak 只替內建的 `admin-cli`、`security-admin-console` 補上；本專案有兩個 client_credentials 呼叫端要自己補：master realm 的 `keycloak-config-cli`（seed Job 與 config-cli 用），與後端的 admin client（`chepb-admin`／`chepb-staging-admin`）。
- 決定：
  1. **seed Job 自動補 scope**：升版後 `keycloak-config-cli` 取得到 token 但 Admin API 回 401（client 還沒帶 `kc-admin-api`）。seed Job 在取到 client_credentials token 後先探一個 Admin API 呼叫，被拒就退回 master bootstrap 管理員密碼（`admin-cli` 自帶受眾）登入，替 `keycloak-config-cli` 補上 scope；補完之後每次都走 client_credentials。密碼登不進去（密碼已改、或 admin 開了 TOTP）時 Job 明確失敗，訊息裡附手動補的主控台步驟。
  2. **同一次補另一個 client**：每次 sync（PostSync）對 `keycloak-config-cli` 與後端 admin client 做加性、冪等的 default scope 指派，補完回頭讀一次確認真的帶上，沒有就讓 Job 失敗，不信任指令的 exit code。26.8 以前沒有這個 scope、或 realm／client 還沒建（首次與 DR，config-cli 在後一個 wave 才建）就略過，下一次 sync 補上。kc 映像沒有 `awk`，解析用 bash 內建。
  3. **config-cli 不刪 client scope**：`IMPORT_MANAGED_CLIENT_SCOPE=no-delete`。匯入檔的 `clientScopes` 只列自己宣告的幾個，預設的 `full` 會連 Keycloak 內建的 `kc-admin-api` 一起刪掉。不在匯入檔替 admin client 寫 `defaultClientScopes`：config-cli 對這個欄位是「列了就只留列的」，會把 `roles` 等現有的 scope 移掉。
  4. **prod**：晉升 kc 到 26.8 前先確認 master 的 bootstrap 管理員沒開 TOTP、密碼與 `chepb-infra-secret` 一致（staging 在 2026-12-05 實測：master 的 `admin` 只有 password 憑證）；不成立時第 1 點的自動補會失敗，要照 Job 訊息手動補一次。升版到 seed Job 補完之間（約一次 sync），後端的帳號管理會回 `IDP_AUTH_FAILED`（502），登入不受影響。
- 取捨：
  - 自動補依賴 bootstrap 管理員密碼可用；這與 seed 原本「client 不存在時用 bootstrap 密碼建立」的前提相同，沒有新增憑證。
  - 升版到 seed Job 補完之間，管理類操作（後端的帳號管理、realm 匯入）不可用；登入與 token 簽發不受影響。
  - 這條路徑已在本機用 26.8.2 映像完整驗證：client 沒 scope 時 401 → 退回 bootstrap → 兩個 client 補上 → client_credentials 打 Admin API 回 200；第二次執行直接走 client_credentials（冪等）；bootstrap 密碼錯時 exit 1 並印出手動步驟。驗證時才發現 #29 的 `awk` 在映像裡不存在，補 scope 被靜默略過。
- 被否決：
  - **`--spi-admin--audience-check-enabled=false`（本決定的初版採用，同日撤回）**：它是建置期選項。StatefulSet 以 `--optimized` 啟動，啟動時發現該值與映像內記錄的不同就 exit 2，staging 的 kc 因此 CrashLoopBackOff（映像仍是 26.7.5 的那一刻，Argo 的 sync 也卡在等它健康）。要讓它生效只能在 `kc.sh build` 帶上，等於所有環境的映像（含 prod 晉升的同一份）都燒進關掉受眾檢查；StatefulSet 另有唯讀根檔案系統，也不能改成非 `--optimized` 在啟動時重建。
  - **升版後請人手動在主控台補 scope（本決定的第二版）**：能自動就不該留人工步驟；自動補失敗時才退回人工，Job 訊息已列步驟。
  - 直接對 Keycloak 資料庫寫 `client_scope_client`：繞過 Keycloak 的快取，要重啟才生效，且 seed Job 的網路政策不連 Postgres。
  - 把 `kc-admin-api` 寫進匯入檔的 `clientScopes`：要複製 Keycloak 內建 scope 的受眾 mapper 定義，之後內建版本一變就分岔；
  - seed Job 在 client_credentials 被 401 時退回 bootstrap 密碼：human admin 開了 TOTP 就走不通（這正是 seed 用 client_credentials 的理由）。

## D28 Postgres 備份重建：Barman Cloud plugin、存在叢集內的 SeaweedFS，先上 staging 再上 prod

- 狀態：已採用（2026-12-05）；staging、prod 都已上線並通過還原演練。prod 以 hotfix tag `prod/v0.104.1` 啟用（見下方「prod 啟用」；生效時點是 prod tag，不是合併進 `main`），第一份基礎備份 14.5 分鐘完成，還原演練的 `app`／`keycloak` 資料與 `keycloak.credential`（含 TOTP 密鑰）的 md5 與線上一致
- 背景：2026-11-06 的 `3bbde99` 把兩區的 Postgres 備份與 WAL 歸檔整個移除（當時的資料庫災難復原模型是「由來源重建，不備份」）。Keycloak 26.8 升版是 prod 第一個無法由來源重建、也不能降版的資料庫遷移（realm 與使用者只存在資料庫），自動回退救不了它，於是需要可還原的備份。
- 決定：
  1. **機制**：Barman Cloud plugin（CNPG 官方路線）。內建 `barmanObjectStore` 自 CNPG 1.26 棄用、1.32 移除，新建的備份不該建在要退場的機制上。plugin 本體由平台庫安裝（`cnpg-barman-cloud-plugin`，目前只裝在 staging）；本庫提供每區的 `ObjectStore`、Cluster 的 `plugins`、`ScheduledBackup`（`method: plugin`）。
  2. **目的地**：叢集內的 SeaweedFS，bucket `chepb-staging-pg-backups`，專用 S3 身分 `chepb-pg-backup`（只限該 bucket 的 Read／Write／List／Tagging）；憑證存 SealedSecret `cnpg-staging-s3-secret`，與 SeaweedFS 的身分設定同步。
  3. **保留期與排程**：每日 02:15（6 欄 cron）一次基礎備份，建立當下立刻備份一次；恢復窗口 7 天；WAL 連續歸檔，可還原到窗口內任一時間點。
  4. **告警**：`CNPGBackupStale`（超過 54 小時沒有成功備份，即連續兩次錯過；或有 CNPG 實例卻沒有任何 plugin 備份指標）。指標用 plugin 自己輸出的 `barman_cloud_cloudnative_pg_io_last_available_backup_timestamp`：CNPG 內建的 `cnpg_collector_last_available_backup_timestamp` 在 plugin 模式下不再更新（staging 實測停在最後一次內建備份），不能用。規則在兩區共用的 base，prod 還沒有備份期間它會如實告警。
5. **prod 啟用**：同一套機制，差異只在名稱與排程。bucket `chepb-pg-backups`、SealedSecret `cnpg-s3-secret`（namespace `chepb`）、每日 02:00 備份（staging 為 02:15），SeaweedFS 的 `seaweedfs_s3_config` 以 prod 的 sealed-secrets 金鑰重新封裝，新增 `chepb-pg-backup` 身分。prod 的網路政策與 staging 不同（`allow-cnpg-egress` 加 8333、`allow-seaweedfs-ingress` 加 `cnpg.io/cluster: chepb-postgres`），清單已隨同調整。
6. **prod 的生效方式**：prod 只跟 `prod/v*` tag，本庫合併進 `main` 不會動到 prod。`promote-prod` 一律晉升全部 staging 映像，直接晉升會把備份啟用與 Keycloak 26.8.2 綁在同一次；兩者的失敗模式與回復方式不同（備份可關、Keycloak 資料庫遷移不可逆），所以備份以獨立的 hotfix tag（`prod/v0.104.1`，由 `prod/v0.104.0` 加備份相關變更組成）先上，確認第一份基礎備份與 WAL 歸檔正常後，才排 Keycloak 升版。
- 取捨：
  - prod 啟用的代價：Postgres pod 重建約 3 分鐘中斷（plugin sidecar 需要重建 pod）；SeaweedFS 因身分設定變更被 reloader 重啟，S3 約 1 分鐘不可用。時間窗由使用者決定。
  - 備份與資料庫在同一台主機：能防誤刪、壞遷移與資料損毀，擋不住主機或磁碟整台壞掉；prod 目前只有單一節點，風險同 staging 且更高。要擋就需要主機外的 S3 相容儲存，目前沒有；補上時只換 `ObjectStore` 的 `destinationPath`／`endpointURL`／憑證，其餘不動。
  - plugin 以 sidecar 跑在 Postgres pod 內：多 500m CPU、512Mi 記憶體（requests＝limits，維持 Guaranteed QoS），第一次啟用要重建 pod。
  - 沒有還原演練過的備份不算備份：staging 合併後要實際還原一次（到暫時的 Cluster）再排 prod。
- 被否決：
  - **沿用內建 `barmanObjectStore`**：1.32 移除，之後 operator 升版會被它擋住，等於又欠一次遷移。
  - **只做 `pg_dump` CronJob**：沒有時間點還原；但可當第二道獨立於 CNPG 的保險，之後需要再加。
  - **主機層快照**：叢集內看不到、也無法在還原演練中驗證，不能當唯一的備份。

## D29 hotfix tag 是一次「晉升」：回退與自動回退都能回到它

- 狀態：已採用（2026-12-05）
- 背景：`promote-prod` 一律晉升全部 staging 內容，要把單一變更（prod 備份啟用，與 Keycloak 26.8 的不可逆遷移分開）單獨上 prod，只能手動建 `prod/v0.104.1`，commit 不是任何晉升的 commit。`prod_tags.py` 原本只把 patch 0 的 tag 當晉升，於是 `rollback --to prod/v0.104.1` 報「commit 不屬於任何晉升 tag」：下一次晉升若退步，自動回退（回到晉升前的 tag）會失敗；手動預設回退也看不見它，會跳過 hotfix 直接回到更早的晉升。
- 決定：
  1. 「晉升」＝同一個 commit 上版本最早的 tag。晉升 tag 與 hotfix tag 都是；回退建的 tag 與被回到的 commit 同 commit，不是。回退的「前一次晉升」從這些裡面選。
  2. 版本標籤所屬的晉升 tag 仍只認 patch 0 的 tag；hotfix 沒有，`prod_tags.py rollback` 第四欄印 `-`，`rollback-prod.sh` 改讀 commit 內的版本標籤檔，並要求它對得上一個已存在的晉升 tag，對不上就失敗、不建 tag。
  3. hotfix 的手動步驟寫進 `docs/promote-prod.md`；hotfix 的變更必須先在 `main`，否則下一次晉升會退掉它。
- 取捨：沒有為 hotfix 建 GitHub Release、也不寫新的版本標籤值（維持基底晉升的版本）。
- 被否決：
  - **用版本算術推基底（`v0.104.1` 的基底是 `v0.104.0`）**：回退建的 patch tag 也可能指向 hotfix 的 commit（`v0.105.1` 回到 `v0.104.1`），這時 `v0.105.0` 是另一個 commit，推錯基底。
  - **hotfix 改走 minor＋1 的晉升 tag（`v0.105.0`）**：`v0.104.1` 已建立且 tag 不能改、不能刪，而且工具要能處理它。

## D30 Renovate 自己等檢查通過才合併，不用 platformAutomerge

- 狀態：已採用（2026-12-02）；取代 D22 取捨中的 Renovate platformAutomerge 一句
- 脈絡：`main` 不設必要檢查（D22），GitHub 原生 auto-merge 會在檢查完成前就合併。
- 決定：`renovate.jsonc` 設 `platformAutomerge: false`，由 Renovate 等檢查通過後合併；資料層與狀態型元件仍由人合併（清單在該檔）。
- 後果：低風險升版仍無人值守；合併時點取決於 Renovate 的執行週期，前提是倉庫已安裝 Renovate GitHub App。

## D31 Langfuse 的 ClickHouse 與 Valkey 搬出 chart，改用自管的官方映像

- 狀態：已採用（2026-12-09）。測試區與 prod 都已切換並驗證；切換用的複製 Job、`copy.sh`、回退腳本與迴歸測試已移除，留在 git 歷史（#68、#69 的合併 commit）。回退不再有現成路徑：舊的 ClickHouse、Valkey PVC 仍保留資料（停在切換前），回退要 revert #68 並手動把資料補回，由人判斷是否值得。舊 PVC 由人刪除。
- 背景：chart 1.5.41 的 ClickHouse、Valkey 都是 `bitnamilegacy` 映像，已停止更新，`audit` 掃出一批可修復的 CRITICAL／HIGH；Langfuse v3 的安全更新到 2027-01-31，v4 需要 ClickHouse ≥25.12。Bitnami 的啟動腳本寫死 `/opt/bitnami`，chart 內無法把映像換成官方的。
- 決定：
  1. 自管 StatefulSet 放 `apps/base/langfuse/`：`clickhouse/clickhouse-server`、`valkey/valkey`，都釘 digest，單副本、不分叢集，以唯讀根檔系統、非 root 執行。Service 名稱 `langfuse-ch`、`langfuse-valkey`，避開 chart 的 Service。
  2. 資料以 `remote()` 邏輯複製，不複製資料目錄：舊伺服器不必停機，可重複執行，可在切換前一再補差量。Valkey 的內容是佇列與快取，不複製，新的從空的開始。
  3. 複製是 Sync hook 的 Job（`job-clickhouse-copy.yaml`、`clickhouse/copy.sh`），兩區各自在 sync 時跑；prod 只在晉升後才跑。切換靠 sync wave 排序：-3 新的 ClickHouse／Valkey、-2 複製腳本、-1 先複製（舊的還在服務）、0 Langfuse 換版並滾動更新、1 等舊 pod 結束寫入後再複製一次並嚴格驗證，最後 `PruneLast` 清掉舊的（PVC 保留）。舊 Service 不存在之後兩個 Job 直接成功，之後的 sync 不受影響。有 TTL 的表只複製、只驗證還沒過期的列（TTL 運算式取自目標的表定義）：舊版留著已過期未清的列，新版 INSERT 就把它們丟掉，全部照比會讓嚴格驗證永遠失敗。迴歸測試是 `tests/langfuse-ch-copy/run.sh`（需要 docker）。
  4. 系統日誌表的設定（移除與 30 天 TTL）從 chart 的 `extraOverrides` 搬到 `clickhouse/server.xml`；根因與依據一併搬過去，chart 端不再有這段。
- 取捨：
  - 並存期間多佔 requests 約 1.2Gi 記憶體與 52Gi 的 PVC 宣告，`langfuse-quota` 記憶體 hard 因此提高到 6Gi，切換完成後可調回。
  - 複製在來源仍有寫入時只保證「補得上」，不保證某一刻完全一致；切換前最後一次在來源停寫後以 `STRICT=true` 驗證。
  - 切換不是零損失：舊 Valkey 佇列裡還沒處理的 job 會遺失（事件本體已在 S3，但不會被處理成 trace）；UI 在新 pod 啟動到最後一次複製完成之間，看不到最近約十分鐘的資料。
  - 驗證只比一小時後仍未過期的列，所以不是逐列比對：來源已過期、目標不留的列不算缺；數量比對也看不出「目標多了切換後的新寫入，剛好蓋掉缺的」，要抽驗請查 UI 或直接比對鍵。
  - 回退要先用 `scripts/ops/run-langfuse-ch-reverse-copy.sh` 把切換後新儲存收到的資料複製回舊的；舊 PVC 保留到 prod 觀察期結束，刪除由人執行。
  - ClickHouse 從 25.2 直接到 26.8：Langfuse 3.227.1 的 37 支 migration 在本機對 26.8 建表、複製、重複複製都通過；Langfuse 本身對 26.x 的行為要在 staging 切換後驗證。
- 被否決：
  - **整個資料目錄複製後原地升版**：本機可行，但舊伺服器必須先停，Bitnami 目錄裡的 `tmp` 符號連結要排除，回退也要停機。
  - **改用 Altinity 或 ClickHouse operator**：多一組控制器與 CRD，單副本不需要；Langfuse chart v2 才要求 operator，到那一步再評估。
  - **繼續用 Bitnami 映像、只升版本**：`bitnamilegacy` 不再發布新映像。

## D32 換版先把映像拉進節點，Keycloak 維持單副本

- 狀態：已採用（2026-12-11）
- 背景：正式區是單節點。`prod/v0.120.0` 晉升時 Keycloak（StatefulSet、副本數 1）先刪掉唯一的 Pod 才拉新映像，ghcr 下載約 256KB/s，端點空了約 14 分鐘，查詢頁的身分檢查失敗。Deployment 的 `maxUnavailable: 0` 留不住這個 Pod：StatefulSet 的滾動更新沒有 surge，`maxUnavailable` 在叢集的 Kubernetes 1.36 不生效，而且該欄位不能為 0。parse-worker 與罰鍰 controller 刻意 `Recreate`，同樣要等映像先在節點上。
- 決定：下載不放在 PreSync Job。`chepb`／`chepb-staging` enforce baseline，hostPath 會被拒，而且 Job 被 sync timeout 殺掉時不該中斷下載。`monitoring` 的常駐 `chepb-image-puller` 用節點上的 `k3s ctr images pull --local`，依序拉 `kc`、`frontend`、`basemap`、`backend`、`parse-worker`、`embedding`，一次一張、一條連線、只拉 linux/amd64。映像參照用 replacements 從工作負載複製到 `chepb-prefetch-request`。ctr 斷線時 containerd 關掉寫入器、不丟掉已寫入的位元組，下次從那個 offset 送 HTTP Range；別人的寫入還在變大時只等，不開第二條連線。PreSync Job 只讀狀態，`activeDeadlineSeconds` 是 3000，低於全域 sync timeout；這一輪失敗就換下一輪繼續等，下載沒有總時限。六張都在節點上才套用工作負載。Keycloak 副本數維持 1。
- 取捨：映像到位之後 Keycloak 仍會重啟一次，單副本無法避免；空窗只剩行程啟動，不再包含整段下載。puller 要以 root 掛上節點的 k3s 與 containerd socket（socket 是 root 才能寫 content store），沒有 hostPID、沒有額外 capability，放在沒有 baseline enforce 的 monitoring。等待 Job 成功後會刪掉；puller、節點上的映像與未完成的 layer 留著。
- 被否決：把 Keycloak 加到兩個副本。單節點，而且行程是 `--cache=local`，不是 Keycloak 的多節點快取。
- 被否決：讓 kubelet 拉映像，或把 Argo 的全域 sync timeout 加到蓋過整段下載。kubelet 在 Pod 被刪時取消拉取，未完成的 layer 會被丟掉；全域逾時是所有 Application 卡住時的收尾，加長只是把下載的牆鐘寫死，而且 controller 逾時走 Terminating、不會 retry。

## D33 envcite-pg 的備份也存進這裡的 SeaweedFS，用專用身分與專用 bucket

- 狀態：已採用（2026-12-15）；envcite-pg 的第一份基礎備份已完成（23 分 23 秒、8.52 GiB），WAL 持續歸檔；還原演練依使用者決定未執行，備份尚未驗證能還原（記在 `envcite-deploy` 的已知缺口）
- 背景：`envcite-deploy` 的 `envcite/envcite-pg`（3 個實例）原本在叢集內完全沒有備份，只有副本。測試區只有這一個 SeaweedFS 可用，D28 的做法可以照搬。
- 決定：
  1. 新 bucket `envcite-staging-pg-backups`（`ensure_bucket` 冪等建立）與新 S3 身分 `envcite-pg-backup`（只限該 bucket 的 Read／Write／List／Tagging，無 Admin）；憑證同步於 `envcite-deploy` 的 SealedSecret `envcite-pg-backup-s3`。
  2. `allow-seaweedfs-ingress` 對 namespace `envcite` 放行 8333，不放 9333。
  3. ObjectStore、Cluster `plugins`、ScheduledBackup 與還原演練都在 `envcite-deploy`；本庫只提供目的地。容量與時間估算寫在那邊的決策紀錄。
- 取捨：
  - 與 D28 相同：備份與資料庫在同一台主機，防不了整機或磁碟損毀；異地副本另案。
  - 兩個專案共用同一個 SeaweedFS：身分設定變更時 S3 約 1 分鐘不可用，兩邊都受影響；bucket 與身分各自獨立，一邊輪替憑證不動另一邊。
  - 身分設定是單一個 SealedSecret（整份 JSON），重封時以活的 Secret 為準，既有身分逐一比對不變後才加新的。
- 被否決：另起一套 SeaweedFS 或 MinIO 給 envcite：多一個要維運的元件，仍在同一台主機，沒有換到更好的隔離。

## D34 辨字閘道走 Cloudflare Tunnel，獨立能力標籤與獨立 Secret，停機時暫停不降級

- 狀態：已採用（2026-12-21）；連線方式由 D37 擴充為網域與 VPN 兩條路徑；第 3 點的廢清書附件部分（`WASTE_REVIEW_OCR_BACKEND` 與 `shadow`）由 D36 取代；`KB_OCR_BACKEND` 仍是 `local`，切換見 [ocr-gateway-secret.md](ocr-gateway-secret.md)；第 2、3 點由 D43 取代
- 背景：統一的辨字服務是一台 Mac 上的 `macos-ai-gateway`（LiteLLM 加 OCR 服務），由 backend（廢清書附件）與 parse-worker（知識庫整頁辨字）呼叫。叢集到它之間經 Cloudflare Tunnel 走公網 HTTPS。
- 決定：
  1. 新能力標籤 `ocr-gateway-access`，對應 `allow-ocr-gateway-access-egress`：只開 TCP 443，排除 RFC1918、CGNAT 與 link-local，作法同 `allow-litellm-egress`。只有 backend 與 parse-worker 掛。
  2. 連線資訊放獨立的 Secret `chepb-ocr-gateway`（`OCR_GATEWAY_URL`、`OCR_GATEWAY_API_KEY`），以 `optional: true` 掛載。主機名與金鑰只存在密文，不進本庫明文。
  3. 兩個開關預設 `local`。先在 staging 設 `shadow` 與離線對照，通過後切 `gateway`，prod 經晉升。
  4. 閘道不可用時不退回本機：parse-worker 讓文件走佇列退避，backend 回 503／502。
- 取捨：
  - Tunnel 在 Cloudflare 邊緣解密，知識庫科室文件未遮蔽，頁面影像會經過 Cloudflare；切 prod 前要有《系統定位、使用角色與資料政策》SC-Q12 的決定。
  - 單機、無備援：閘道停機期間知識庫解析暫停。
  - Cloudflare 的位址不固定，出口只能以 443 加私網排除表達，無法釘住目的地；這與 litellm 對外部 LLM 的出口同一個寬度，限制它的是 API key 與閘道端的發布路徑。
  - 沒有專屬告警：現有的知識庫積壓指標只在統計端點被開啟時才更新，不可靠；要先有 app 側的閘道呼叫計數。
- 被否決：
  - **掛 `internet-egress`**：另開 80、語意是給 CronJob 的外部資料同步，範圍比需要的寬。
  - **放進 `chepb-app-secret`**：它的加密來源落後叢集現值，重封流程已停用。
  - **經 litellm-proxy 轉送**：模型登錄在 DB、由系統設定頁管理，且辨字請求帶逐字框等額外欄位與大張影像，經一層 proxy 要另驗證轉發行為；不增加這一跳。

## D35 audit 對「現在就該處理」的漏洞紅燈，並比對上游專案自己的安全公告

- 狀態：已採用（2026-12-22）
- 背景：LiteLLM 的公告只在 `BerriAI/litellm` 的 repo 清單、不在全球漏洞庫，Trivy 掃不到；Renovate 也不管 LiteLLM。Trivy 那步有可修復漏洞也只警告、run 維持綠燈，沒有人會看。版本落後時沒有任何東西提示。
- 決定：
  1. `audit` 加一步 `ci/scripts/check-upstream-advisories.py`，拿 `deployed-images.txt` 的 tag 比對上游 repo 的公告清單；追蹤哪些元件在腳本的 `COMPONENTS`。
  2. LiteLLM 映像釘 `:vX.Y.Z@sha256:…`，版本從清單讀得到。
  3. 上游公告：同大版本內有更高的修復版就紅燈，本線（major.minor）沒有修復版也算；沒列修復版、只修在下一個大版本、範圍讀不懂的只警告。
  4. 清單裡的元件不在映像清單、tag 讀不出版本、公告讀不到，一律紅燈。
  5. Trivy：可修復的 CRITICAL 紅燈，可修復的 HIGH 只警告。
  6. 查證為不受影響的寫進 `ci/security/deployed-images.openvex.json`（OpenVEX，兩步共用）：要有標準理由與說明、綁套件版本，換版即失效。作法同程式碼庫的 VEX。
- 取捨：
  - 本線仍在維護、某則公告只修在較新的線時同樣紅燈：升版，或查證不受影響。
  - HIGH 多是上游映像的基底套件，紅燈只能等上游重建，所以不擋；代價是 HIGH 仍要靠人看。
  - 上游公告的版本欄位是自由文字，打錯或漏填的要靠人讀警告。
  - Argo CD 由平台庫部署，本庫清單沒有版本，不在上游公告檢查內。
- 被否決：
  - **本線有修復版才紅燈**：上游只替部分小版本線出修復版，停在停掉的線上時連 critical 都只剩警告。
  - **HIGH 也紅燈**：決定當天多數第三方映像都有可修復的 HIGH，紅燈不會消失。
  - **`.trivyignore` 或忽略清單**：分不出「不受影響」與「先不管」。
  - **手寫一份版本清單給檢查讀**：會跟清單漂移。

## D36 廢清書附件辨字只走閘道，用獨立的布林開關，不留本機辨字與 shadow

- 狀態：已採用（2026-12-23）；取代 D34 第 3 點的廢清書附件部分，其餘不變。兩區都關閉；第 3 點的業主同意條件由 D39 取代；第 1 到 4 點的環境變數開關由 D43 取代
- 背景：D34 讓廢清書附件先取本機 RapidOCR 的結果、以 `shadow` 對照，再切到閘道。但 backend 映像沒有安裝 RapidOCR；要照原路徑走，得先把它裝進線上 API 的映像，讓 API 行程負擔轉圖與辨字，而這條路徑切換後就要移除。
- 決定：
  1. backend 的 `WASTE_REVIEW_OCR_BACKEND`（`local`／`shadow`／`gateway`）換成 `WASTE_REVIEW_OCR_ENABLED`。`"true"` 把檔案送辨字閘道，轉圖與辨字都在閘道，失敗如實回報；`"false"` 掃描頁不辨字。
  2. 開關獨立，不以有沒有設 `OCR_GATEWAY_URL` 判斷：知識庫共用同一組 `OCR_GATEWAY_*`，替知識庫封裝機密時不該連帶開啟廢清書。
  3. 兩區先設 `"false"`。staging 用 overlay patch 開啟；正式區等業主同意後才開。順序見 [ocr-gateway-secret.md](ocr-gateway-secret.md)。
  4. 知識庫的 `KB_OCR_BACKEND` 不變，仍照 D34 先離線對照再切換。
- 取捨：
  - 沒有本機結果可對照，附件的辨字品質要在 staging 開啟後以實際結果判斷。
  - 閘道停機時，掃描附件辨不了字，使用者會看到錯誤。
  - 清單先於程式合併：還不認得新變數的映像會忽略它，沿用自己的預設值 `local`，與改動前相同。
- 被否決：
  - **把 RapidOCR 裝進 backend 映像，照 D34 先跑 `shadow`**：線上 API 多背一份只在遷移期使用的模型與記憶體。
  - **每頁先在本機辨字檢查，再送閘道**：每頁多辨一次，影像品質差的頁在本機一樣會誤判。

## D37 辨字閘道支援網域與 WireGuard 兩條路徑，先走網域

- 狀態：已採用（2026-12-23）；第 5 點（閘道主機端的做法）與「正式區的廢清書附件不適用網域」由 D38 取代；擴充 D34 的連線方式，其餘（獨立 Secret、停機時不退回本機）不變。目前先走網域；VPN 的清單先就位，兩區的端點副本數是 0，等各區放行 UDP 埠並封裝機密後才開；第 1、2 點的「由 Secret 選擇、改密文」由 D43 取代
- 背景：Cloudflare Tunnel 架起來快，叢集端不用開埠，但它在 Cloudflare 的節點解密，未遮蔽的頁面影像會經過第三方。要能不等 VPN 建好就先用，又能在需要時改成影像不經第三方。
- 決定：
  1. 兩條路徑並存，由 Secret 的 `OCR_GATEWAY_URL` 選擇。能力標籤 `ocr-gateway-access` 同時放行 443（D34 的範圍）與叢集內的 VPN 端點 `chepb-ocr-vpn` 的 4000。
  2. 斷線時不自動改走另一條。兩條路徑能看到影像的對象不同，換路徑是資料政策的決定，由人改密文。
  3. VPN 兩端都跑 [`wireproxy`](https://github.com/windtf/wireproxy)（ISC 授權）。它在使用者空間實作 WireGuard 與 TCP/IP，不需要 root、`NET_ADMIN` 或主機網卡，符合 namespace 的 Pod Security 限制。
  4. 叢集端只等連線、不寫 `Endpoint`；閘道主機主動連入每區的 NodePort UDP 31820，所以它不用開埠，也不需要固定位址。
  5. 閘道主機每區跑一個獨立的 `wireproxy`，由 launchd 常駐，另有定時檢查在握手中斷超過五分鐘時重啟。規格與驗收見 [ocr-gateway-secret.md](ocr-gateway-secret.md)。
  6. 叢集端的探針只看 wireproxy 自己，不看閘道主機在不在線。wireproxy 的 `/readyz` 能反映對端狀態，但 Argo CD 把沒有可用副本的 Deployment 判成 Progressing，後面的 sync wave 與 PostSync 都會等它；閘道主機關機就會卡住整區的部署。
  7. 副本數由密文決定：base 是 0，各區在加入 SealedSecret 的同一個 PR 改成 1。用 `optional` 掛載不可行，wireproxy 缺設定會直接結束，結果同樣是 Progressing。
  8. 叢集端映像用上游官方的 `ghcr.io/windtf/wireproxy`，釘 commit 標籤與 digest。最新發行版 v1.1.3 不能用：它在 Linux 6.7 以上會被自己的 Landlock 規則擋住 `TCPClientTunnel` 的埠（[#218](https://github.com/windtf/wireproxy/issues/218)），連不到對端時也不關閉呼叫端的連線（[#223](https://github.com/windtf/wireproxy/pull/223)）。兩項都已在 `main` 修正，尚未發行。閘道主機是 macOS，沒有 Landlock，用 v1.1.3。
- 取捨：
  - 只要還支援網域，掛標籤的 pod 就保有對網際網路 443 的出口；影像走哪裡靠網址控制，網路政策擋不了。
  - VPN 每區多開一個對外的 UDP 埠。WireGuard 對沒有正確金鑰的封包不回應，但防火牆規則與金鑰輪替由人維護。
  - 走 VPN 時閘道主機離線，pod 仍是 Ready，呼叫端要等到自己的逾時才失敗，也沒有專屬告警；現況用 `/metrics` 的 `last_handshake_time_sec` 人工查。
  - VPN 是 TCP 層，不像 Cloudflare Tunnel 能只放行呼叫路徑：掛標籤的 pod 連得到閘道的 Admin UI 與管理 API，擋它的是閘道的登入與管理金鑰。
  - MTU 降到 1280：pod 網卡是 1450（VXLAN），外層標頭佔 60，留餘裕給中間網路；每個封包載得少一點。
  - commit 標籤沒有版本可比，Renovate 不會提更新；已知漏洞由 `audit` 每週掃描提示。
- 被否決：
  - **只留網域**：影像一定要在第三方節點解密，正式區的廢清書附件不適用。
  - **只留 VPN**：要等對外埠與金鑰都備妥才能開始用。
  - **一個 `wireproxy` 同時連兩區**：少一個行程，但重啟或換金鑰會讓兩區一起中斷。
  - **主機層的 `wg-quick`**：要 root 與主機網卡，設定不在 git，叢集重建時容易漏；與 Cilium 共用主機路由也有風險。
  - **`hostNetwork` 或 `hostPort`**：正式區 namespace 的 baseline 兩者都擋；`hostPort` 本叢集的 Cilium CNI 也不實作。
  - **由叢集連到閘道主機**：閘道主機要開對外埠並有固定位址。

## D38 兩區都先走網域；閘道主機端的 VPN 由閘道倉負責

- 狀態：已採用（2026-12-23）；取代 D37 第 5 點，以及 D37「只留網域」項下對正式區廢清書附件的限制，其餘不變；第 2 點與取捨的業主同意條件由 D39 取代
- 背景：D37 讓正式區的廢清書附件只能走 VPN，並在本庫的手冊寫了閘道主機端的安裝與常駐設定。但 VPN 是閘道本身的功能，不只給這個叢集用；閘道倉也有自己的服務管理與金鑰存放方式。
- 決定：
  1. 測試區與正式區、知識庫與廢清書附件，全部先走網域。VPN 不再是正式區開啟的前提。
  2. 正式區的廢清書附件仍要業主同意後才開，同意的內容要包含影像會在 Cloudflare 的節點解密。知識庫切 prod 前仍要有 SC-Q12 的決定。
  3. 閘道主機端的 VPN（安裝、金鑰、常駐、斷線恢復）由閘道倉的程式與文件提供。本庫只留叢集端的清單、機密封裝，以及換到 VPN 前的驗收條件。
- 取捨：
  - 走網域期間，影像會經過第三方。掃描檔可能夾帶身分證明頁，要先讓業主知道。
  - 叢集端的 VPN 清單先留著，副本數 0：啟用只差封裝機密與開埠，代價是每區多一個沒有後端的 NodePort。
- 被否決：
  - **本庫繼續寫閘道主機端的步驟**：同一套設定寫在兩個倉，會各自改而對不上。

## D39 正式區的廢清書附件辨字不以業主同意為前提

- 狀態：已採用（2026-12-23）；取代 D36 第 3 點與 D38 第 2 點、取捨中的業主同意條件，其餘不變
- 背景：D36、D38 要求業主同意後，才開正式區的廢清書附件辨字。
- 決定：
  1. 廢清書附件（整份，含夾帶的身分證明頁）經 Cloudflare 送自管的辨字閘道，不需要業主另行同意。
  2. 正式區開啟前要定案 `CI-29`：影像、辨識結果與判定紀錄的保存年限與銷毀方式。
- 取捨：
  - 走網域期間，Cloudflare 在自己的節點解密，掃描檔可能夾帶身分證明頁。測試區不要放真實案件。

## D40 回退前比對 migration：只新增的讓舊版直接起來，破壞性的擋下

- 狀態：已採用（2026-12-23）；更正 D18 對資料庫 schema 的假設
- 背景：D18 認為 migration 採 expand/contract，舊程式就能跑在新 schema 上。程式讀寫沒問題，但舊版後端根本起不來：資料庫的 `alembic_version` 是舊映像裡沒有的 revision，`run-migrations` 的 `alembic upgrade heads` 會以 `Can't locate revision` 失敗。`maxUnavailable` 是 0，所以新版後端繼續服務，前端、解析 worker 與裁罰 controller 卻已換回舊版，成為新舊混跑。2026-12-23 `prod/v0.143.0` 上線後查退版作法時發現，以 `prod/v0.142.0` 的程式重現；沒有實際發生過。只要晉升帶了新 migration，之後的手動與自動回退都會遇到。
- 決定：
  1. 正式區的 `run-migrations` 遇到資料庫比映像新，就不升級、照常啟動（`run_migrations.py`，由清單帶，以 `MIGRATIONS_ALLOW_NEWER_DATABASE` 開啟）。其他工具的預設也是如此：[Flyway](https://documentation.red-gate.com/fd/flyway-ignore-migration-patterns-setting-277579002.html) 忽略 `future` migration，[Rails](https://github.com/rails/rails/blob/main/activerecord/lib/active_record/migration.rb) 與 [Django](https://github.com/django/django/blob/main/django/db/migrations/loader.py) 升級時略過沒有檔案的版本；Alembic 沒有這個選項。
  2. 測試區用同一支腳本但不開啟，照樣失敗。那裡沒有回退，映像缺少資料庫的 revision 代表 migration 檔被刪掉或改名，要當場看到。
  3. 建回退 tag 之前，`migration_gate.py` 比對目標映像與 prod 已套用的 migration。跨過標了 `expand-contract-exempt` 的就擋下；目標版本沒有第 1 點的腳本，跨過任何 migration 都擋下。以破壞性變更為界、回退前先檢查，也是大型服務公開的部署手冊採用的作法（出處見本決策的 PR）。
  4. 由人 `alembic downgrade` 之後，以 `db_revision` 告知資料庫現在的 revision。流程不自動降版。
  5. 晉升前檢查新映像包含 prod 已套用的全部 revision。有了第 1 點，缺 revision 的映像會讓後面的 migration 無聲漏跑，不再當場失敗。
- 取捨：
  - CI 讀不到資料庫，「已套用」由最近一次晉升起各 tag 的映像推定。migration 其實沒跑成功時會多擋，不會漏擋。
  - migration 清單讀自映像裡的檔案，是「應用事實只從 label 取得」的例外。label 沒有這份清單，而要回去的正是已發布、補不了 label 的映像。檔案在單獨一層，只下載那一層。
  - 標記的意思是「程式碼庫的檢查判定為破壞性，作者說明了為何仍可執行」，其中有些舊版其實讀得了。仍一律擋下：標記裡的理由只對當時的前一版成立，機器判斷不了。
  - 原生 SQL 的破壞性變更沒有標記就看不到，這是程式碼庫那項檢查既有的範圍。
  - 帶破壞性 migration 的晉升退步時，prod 會留在退步的新版，直到有人處理。
  - 回退從此需要 `GHCR_TOKEN` 與讀得到映像的 registry；讀不到就不回退。
- 被否決：
  - **跨過任何 migration 都擋**：改動較小，但帶 migration 的晉升都失去自動回退，而 expand/contract 的目的正是讓舊版能接著跑。
  - **只改 `run-migrations`，不在回退前比對**：跨過破壞性 migration 時舊版會起來再出錯；`prod/v0.143.0` 以前的目標仍會新舊混跑。
  - **回退時自動 `alembic downgrade`**：新版還在服務就改掉它的 schema，`downgrade()` 也可能丟資料。
  - **`alembic stamp` 回舊的 revision**：版本紀錄與實際 schema 不符，下次晉升會重跑已套用的 migration。
  - **由 `alembic` 的錯誤訊息判斷資料庫較新**：訊息一改就失效，而且要等到回退時才知道。

## D41 smoke test 等叢集公布「這一版換好了」才開始驗；等不到就報未驗證

- 狀態：已採用（2026-12-24）；取代 D18、D20 的固定等待
- 背景：D18 固定等 7 分鐘再驗。D32 之後，換版前要先把映像拉進節點，實際換版遠晚於 7 分鐘。`prod/v0.144.0`（UTC）：22:34:01 建 tag，22:38:01 Argo CD 開始同步，約 22:41 smoke test 第一輪就全過、run 結束，22:50:43 後端與 Keycloak 才開始換，22:53:38 才全部是新版。測到的是舊版，自動回退對新版沒有作用。`prod/v0.142.0`、`prod/v0.143.0` 也是 run 成功後 14 到 18 分鐘才換版。事後在換版後手動補測，結果正常。
- 決定：
  1. 同步的最後一步由叢集自己確認。PostSync Job `chepb-rollout-verify` 以 `kubectl rollout status` 檢查後端、前端與 Keycloak；通過後，下一個 wave 才套用 HTTPRoute，由閘道對 `/-/release/<版本>` 回 204。版本取自 D9 的標籤，不另寫一份。
  2. `promote-prod` 等到這次的版本回 204 才開始檢查，最多一小時。前端對任何路徑都回 200，所以只認 204。
  3. 等不到仍跑檢查：換到一半壞掉時要能回退，所以退步照樣回退。沒有退步也不算通過，以 exit 5 紅燈回報「未驗證到新版」，不回退：多半只是映像還沒拉完，舊版服務正常，退掉只會白費這次晉升。
  4. 自動回退後的複驗也等被回到的版本換好。
  5. 部署門禁 `check-release-signal.py` 驗渲染結果：wave 順序、路徑、版本，以及 Job 的檢查對象與權限。這些跑掉時建置照樣成功，但訊號會提早出現或永遠不出現。
- 為什麼要 Job，不只靠 wave 順序：Argo CD 進下一個 wave 前會等前一個 wave 健康，但只算這次同步有處理的資源。`ApplyOutOfSyncOnly` 之下，失敗後的重試會略過已套用的資源，不看它的健康。前端的滾動更新卡住十分鐘後，第一輪同步失敗，重試就會略過它，一路走到最後（讀 Argo CD v3.5 的 `sync_context.go` 確認，未在叢集重現）。
- 對外多說了什麼：任何人猜中版本號，就知道那一版換好了沒。版本號與各版映像本來就在公開的 Releases 頁；後端的 commit、環境名稱與依賴狀態仍不公開，`/api/v1/health` 維持 404（D18、D20 的理由不變）。
- 取捨：
  - `promote-prod` 要跑到換版完成，通常多十幾分鐘；期間 `rollback-prod` 會排隊，要先取消這個 run。
  - 滾動更新沒完成時，同步現在會標成失敗並重試，每次重試都重跑 Keycloak 的兩個設定 Job（冪等）。之前是重試一次就顯示成功。
  - 只確認三個工作負載，其他的不影響 smoke test 的兩項檢查。
  - staging 也跑這個 Job，讓權限與網路規則先在 staging 驗過；公布用的 HTTPRoute 只有正式區有。
  - 第一次帶上這項改動的晉升若自動回退，舊版還沒有這個路徑，複驗會報「未驗證到回退後的版本」。
- 被否決：
  - **把固定等待加長**：下載時間隨連線變動，慢的時候要跨好幾輪同步（D32）；任何固定值不是太早就是白等，而且仍分不出新舊版。
  - **比對前端的 `/version.json`**：前端映像沒變的晉升不會改變它，前端換了也不代表後端換了。
  - **後端在公開回應帶版本，或重開 `/api/v1/health`**：公開後端版本，要改程式碼庫；理由同 D18、D20。
  - **由 Argo CD 通知回寫 GitHub commit status**：叢集內要放一把能寫本庫的憑證，違反 D22，而且要改平台庫。
  - **正式區拿掉 `ApplyOutOfSyncOnly`**：重試就會看全部資源的健康，可以不用 Job；但它改變整個 Application 每次同步的行為，影響比多一個 Job 大。
  - **等不到就當退步並回退**（D19 的作法）：D32 之後，等不到多半是下載慢，不是新版壞。

## D42 應用層的 pod 設 `ndots: 2`，叢集內完整名稱不再先出叢集查一輪

- 狀態：已採用（2026-12-24）
- 背景：正式區約一成的民眾問答追蹤沒有 `citizen-answered` 評分。30 天內漏掉的 23 筆，逐筆都對到後端在連線階段逾時（`ConnectTimeout`，上限 2 秒）；同期 8 筆 `ReadTimeout` 的評分其實都寫進去了。慢的不是 Langfuse，是名稱解析：
  - pod 預設 `ndots: 5`，而 `<服務>.<ns>.svc.cluster.local` 只有四個點，會先逐一補上 search 網域去查。search 清單除了叢集的三個後綴，還繼承節點主機的網域（雲端商與私網各一個）。補上主機網域的查詢由 CoreDNS 轉給外部 DNS，實測 0.1 到 2.3 秒。CoreDNS 只快取 30 秒，所以流量稀疏時幾乎每次都重查。
  - 在正式區後端 pod 內量同一個名稱（每次都等快取過期）：預設值 164 到 316 毫秒，偶爾超過 2 秒；`ndots: 2` 約 7 毫秒，與單段服務名稱相同。模型上游的外部主機名稱也一樣，最慢量到 2 秒，改後 5 毫秒。
  - 測試區的節點沒有額外的 search 網域，同期沒有任何一筆逾時。
- 決定：
  1. `apps/components/pod-dns` 對兩區應用層的每個 pod 範本設 `ndots: 2`。Kubernetes 文件就以 [`dnsConfig`](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/#pod-dns-config) 的這個選項為例。
  2. 部署門禁 `check-workload-runtime-expectations.py` 驗渲染結果，新的工作負載漏掉就擋下。名稱解析變慢不會讓任何清單檢查或健康探針失敗。
- 取捨：
  - 只有一個點的外部名稱仍會先走 search 清單。取 1 可以連它們一起解決，但 `<服務>.<ns>` 會變成先出叢集。
  - 第一次套用會重啟應用層的每個工作負載。只有一個副本的 Keycloak 會短暫不能登入。
  - 不含 `infrastructure/` 與 Langfuse 的 ClickHouse、Valkey：它們只接受連線，不值得為此重啟。
  - 不含 Langfuse 的 web 與 worker：它們由 chart 部署，要改 `clusters/<env>/` 的 values。它們連物件儲存也用四個點的名稱，所以 `ReadTimeout` 還可能出現，但不會漏記。
- 被否決：
  - **把評分的逾時調大或加重試**：每次仍要先等那一輪查詢，其他用到完整名稱的呼叫也照樣慢。
  - **名稱結尾加點**：只修到改過的那幾個設定值，而且結尾的點會進到 HTTP `Host` 與 TLS 名稱比對。
  - **拿掉節點主機的 search 網域**：能連叢集共用元件一起解決，但那是主機層的狀態，本庫看不到也守不住，換主機就會再出現。

## D43 辨字閘道的連線與啟用只由系統設定管理，本庫不帶 Secret 與開關

- 狀態：已採用（2026-12-28）；取代 D34 第 2、3 點、D36 第 1 到 4 點的環境變數開關，以及 D37 第 1、2 點由密文選擇路徑的做法
- 背景：app 改由系統設定頁保存閘道網址、金鑰與啟用狀態（[KMENV/chepb-env-ai#344](https://github.com/KMENV/chepb-env-ai/pull/344)），不再讀 `WASTE_REVIEW_OCR_ENABLED`、`KB_OCR_BACKEND` 與 `OCR_GATEWAY_*`。清單裡留著這些值會讓人以為改清單有作用。
- 決定：
  1. 移除上述環境變數、Secret `chepb-ocr-gateway` 與它的掛載。網域或 VPN 由系統設定的閘道網址選擇，做法見 [ocr-gateway-secret.md](ocr-gateway-secret.md)。
  2. 能力標籤 `ocr-gateway-access` 的出口政策與 VPN 端點（含 Secret `chepb-ocr-vpn`）照舊：系統設定填的網址仍要連得到。
  3. 不留相容讀取。尚未晉升新版的正式區跑舊映像，這些變數全部不設時取程式預設值（廢清書不辨字、知識庫本機辨字），與移除前清單所設的值相同。
- 取捨：
  - 連線與啟用不再經 git，變更紀錄看系統設定的稽核，重建叢集後要靠資料庫備份或重填。
  - 網路政策無法限制影像實際送往哪個網址，由有系統設定權限的人決定。

## D44 清單只留有作用的設定：環境名只來自 Secret，兩區相同的政策放 base，退役完成任務的守門

- 狀態：已採用（2026-12-30）
- 背景：清單累積了不影響執行結果的設定，讀的人要逐一確認它們沒有作用。逐項比對渲染結果與兩區 live 後：
  - staging 有 14 支 CronJob patch 只重寫 `suspend`，11 支寫的是預設值、3 支重複 base。
  - 兩個 overlay 用一條列舉 26 支 CronJob 的正則注入 `ENVIRONMENT`，新增 CronJob 漏列也不會報錯。被列舉的容器都已 `envFrom` `chepb-app-secret`，其中的 `ENVIRONMENT` 就是該區的值，後端與未列舉的 CronJob 本來就靠它。
  - `allow-kg-extraction-egress` 放行的兩個對象，`allow-litellm-access-egress` 與 `allow-dns` 都已放行；NetworkPolicy 是聯集，移除它不減少任何連線。
  - 21 支 NetworkPolicy 在兩區除了 namespace 逐字相同，改一邊漏另一邊不會有檢查失敗。
- 決定：
  1. `ENVIRONMENT` 只由 `chepb-app-secret` 提供，清單不另寫。新的 CronJob 要讀設定就 `envFrom` 這份 Secret。
  2. 兩區相同的 NetworkPolicy 放 `apps/base/network`，overlay 的 `network/` 只放該區不同的。`infrastructure/base/valkey-cache` 由兩區共用，staging 只 patch 不同的欄位。這兩項搬動前後渲染結果逐位元組相同。
  3. 移除 `check-staging-environment-override.py`：它找 base 裡寫死的 `ENVIRONMENT=production`，現在一處都沒有。
  4. 移除 `check-no-legacy-platform.py`：遷移已完成。git 來源由 `check-argocd-source-repos.py` 驗、映像由 `check-pinned-image-digests-exist.py` 驗，比對字樣沒有多擋到什麼，卻要求每次重建 Argo CD 的 schema 都手動刪掉上游的一段定義。
  5. 移除 golden eval 的 Grafana 儀表板 ConfigMap：兩區都沒有 Grafana。指標照常進 Prometheus。
- 取捨：`chepb-app-secret` 若漏了 `ENVIRONMENT`，CronJob 會跟後端一起取到程式預設值；兩者同源，後端的異常會先被看到。
- 被否決：把正則改成選全部 CronJob（仍是同一個值的第二個來源）。

## D45 移除不再使用的工作負載：初始化收成一支、暫停的單階段排程改由流水線建 Job、一次性量測結案

- 狀態：已採用（2026-12-30）；`stale-job-reaper` 的退役條件不變（D15）；「保留」列的 `purge-delisted-statutes*` 由 D48 移除
- 背景：兩區清單留有做完的一次性作業、已併入流水線的暫停排程，以及每 10 分鐘空轉一次的初始化檢查。以下每一項都無狀態，刪除前以全倉搜尋、渲染結果與兩區 live 確認沒有人使用。
- 決定：
  1. 初始化收成一支 `chepb-data-init`，兩區共用、每小時一次。原本三支（行政區界、門牌、法規）各自每 10 分鐘一次，每區每天 432 個 pod，幾乎每次都是「已載入，結束」。判空、各步逾時、一步失敗不擋下一步都照舊。新環境最多多等一小時，不想等就手動建 Job。
  2. 移除暫停中的 `sync-moj-laws`、`sync-moenv-interpretations`、`sync-penalty-amount-tables`、`reconcile-penalty-amounts`：四段都在 `chepb-legal-ontology-pipeline` 裡。單獨重跑一段改由流水線的 CronJob 建 Job 再換掉指令（[one-off-jobs.md](one-off-jobs.md)）。`run-force-sync-moj.sh` 也改用這個做法，移除手抄的 `job-force-sync-moj.yaml`：它在測試區也寫 `ENVIRONMENT=production`，又繞過 pooler 直連資料庫。
  3. 移除 `sync-moenv-penalty-reenrich-backfill`：同一指令由 `chepb-sync-moenv-penalty-cases` 建 Job 即可，量大時用 `PENALTY_ENRICH_CONTROLLER_RE_ENRICH`。這個開關要走 PR；先前註解寫的 `kubectl set env` 會被 selfHeal 改回。
  4. 移除 `backfill-kb-content-type`：它自訂的退役條件是兩區 `kb.documents.content_type` 沒有空值，2026-12-30 查得測試區 0/878、正式區 0/968。
  5. 結束 `probe-structured-output-window`（2026-09 起量「上游結構化輸出失效會持續多久」），門禁裡對應的 deadline 規則一併移除。最近 28 天 2,685 輪、16,244 次取樣，空輸出 0 次、錯誤 249 次；其中 206 次落在 2026-12-07 約四小時四十五分的上游中斷，其餘是三十分鐘內的短中斷與零星單發。中斷長度遠超過請求內重試的跨度（27 秒），拉長重試間隔救不了；中斷本身由 `llm-upstream-probe` 與後端斷路器發現。
  6. 移除 `report-citation-alce` 與專屬 NetworkPolicy：標籤寫在固定樣本裡，每週算出同一個結果。
  7. 移除壓測用的三條 NetworkPolicy 與 `LLM_RATE_LIMIT_EXEMPT_AZPS`：壓測腳本已不在任何一個庫。DAST 的帳號從此與一般帳號受同樣的限速。
  8. 移除 PriorityClass `chepb-dev`、`chepb-dev-bulk`、`chepb-dev-batch`、`chepb-prod-bulk`、`chepb-staging-bulk`：沒有 dev 叢集，解析 worker 早已改用服務等級。
  9. 移除正式區兩個 pooler 的 VPA：Deployment 由 CNPG 的 Pooler 擁有，VPA 回報 `ConfigUnsupported`，57 天沒有任何建議值。
- 取捨：初始化三步共用一個 Job，法規首次載入的幾小時內，行政區界若載入失敗要等這一輪結束才會重試。
- 保留：`purge-delisted-statutes*` 與 `enqueue-*-reparse*` 還有待辦的資料；`stale-job-reaper` 等 D15 的條件。
- 被否決：把初始化併進每日或每週的同步排程（新環境要等到隔天或隔週才有資料）；改回 Argo CD PostSync hook（法規首次載入要數小時，會卡住整個 Application 的 sync）；留著暫停的 CronJob 當範本（與流水線各寫一份資源與環境變數，已經走樣過一次）。

## D46 兩區的應用 namespace 由 Pod Security `baseline` 升到 `restricted`

- 狀態：已採用（2026-12-30）；正式區在下一次晉升生效
- 背景：`chepb` 與 `chepb-staging` 只擋 `baseline`，`restricted` 停在警告與稽核。先前沒升的理由是 `restricted` 要求 `readOnlyRootFilesystem` 以及有不相容的工作負載；前者不正確（官方的 Pod Security Standards 沒有這一項），後者已經不存在。標籤的版本停在 v1.34，叢集是 v1.36。
- 查證（2026-12-30，兩區都做）：
  - 對 namespace 以伺服器端 dry-run 貼 `enforce=restricted`（v1.36），現有的 pod（含 CNPG 與 pooler）沒有任何違規警告。同一個指令對 `langfuse`、`monitoring` 會列出違規。
  - 清單裡的每個 pod 範本（含暫停的 CronJob 與 initContainer）逐一送伺服器端 dry-run，只有故意放進去的違規對照被警告。
- 決定：
  1. `enforce`、`warn`、`audit` 都是 `restricted`，版本釘 v1.36。
  2. 同一組值寫在三個地方，要一起改：`clusters/base/appset-chepb-infrastructure.yaml` 的 `managedNamespaceMetadata`、`apps/overlays/staging/namespace.yaml`、`infrastructure/base/namespace/namespace.yaml`。測試區的 Namespace 由兩個 Application 寫入，只改一處會互相蓋回；少宣告 `enforce` 的那一邊同步後，標籤可能整個消失。
  3. 移除 `patch-psa-enforce.yaml`，`enforce` 直接寫在 Namespace 裡。
- 影響：標籤只在建立 pod 時檢查，不會重啟現有的 pod。臨時除錯的 pod 也要符合：`kubectl debug` 加 `--profile=restricted`，`kubectl run` 要自帶 `securityContext`。
- 退回：三處一起改回 `baseline`。
- 不在範圍：Langfuse、監控等第三方元件的 namespace，它們的 chart 還不符合 `restricted`。

## D47 資源設定以實測為準：LiteLLM 記憶體 request 減半，正式區 Keycloak 上限與測試區相同

- 狀態：已採用（2026-12-30）；正式區在下一次晉升生效
- 背景：兩個設定的理由經查不成立，或兩區不一致：
  - LiteLLM 以「Guaranteed QoS」為由要 3Gi 記憶體，但 CPU 的 request 與 limit 不相等，實際一直是 Burstable。兩個副本多佔 3Gi 配額，沒有換到任何保護。
  - 正式區 Keycloak 的上限是 500m／1Gi，低於測試區的 2 核／2Gi。
- 決定：
  1. LiteLLM 記憶體 request 由 3Gi 降為 1536Mi，limit 維持 3Gi。兩區 15 天峰值 1112Mi。配額由 `check-*-quota-headroom.py --write` 重算：測試區 40Gi → 37Gi，正式區 44Gi → 41Gi。
  2. Keycloak 上限 2 核／2Gi 寫在 base，測試區不再覆寫。request 不變，正式區 VPA 的 `maxAllowed` 跟著上限改。
  3. 暫停中的 CronJob 範本補上 `timeZone` 與 `startingDeadlineSeconds`，解除暫停時不必再想起來；`housekeeping-frequent` 的 `/tmp` 補 `sizeLimit`。
  4. `apps/base` 的 Keycloak 映像只換完整路徑，不寫版本：原本的 tag 與 digest 早已過期，兩區都由 overlay 覆寫，留著只會讓人誤以為在用。
- 取捨：記憶體 request 降低後，節點記憶體用盡時核心選中 LiteLLM 的分數略升（`oom_score_adj` 依 request 佔節點記憶體的比例計算，正式區約 947 → 973）。用量仍低於 request，kubelet 的壓力驅逐不會先選它。
- 被否決：把 LiteLLM 的 CPU 也設成 request＝limit 來得到真正的 Guaranteed（CPU 用量平常極低，會多佔配額並引入 CFS 節流）。

## D48 移除已用完的 `purge-delisted-statutes` 與 `purge-delisted-statutes-apply`

- 狀態：已採用（2026-12-30）；正式區在下一次晉升生效
- 背景：這兩支是一次性、手動觸發的 CronJob，用來把官網已下架、不會再同步的遷移殘留規範移出 `reg.*`。D45 因為測試區還有待處理的規範而留著它們。
- 查證（2026-12-30）：指令只收 `extractor_version` 是空值的規範，兩區 `reg.statutes` 都已是 0 筆。兩支在兩區都是暫停，從沒有自動排程過。
- 決定：兩個檔案從 base 移除。應用端的 `chepb.cli.purge_delisted_statutes` 在這之後才移除，避免清單指向不存在的模組。
- 之後若再出現下架的殘留規範：依 [one-off-jobs.md](one-off-jobs.md) 處理，不恢復常駐的暫停排程。

## D49 移除全部 VPA，資源值只由清單決定

- 狀態：已採用（2026-12-31）；正式區在下一次晉升生效
- 背景：叢集元件朝無人值守收斂。正式區的 VPA 全是 `Off`，建議值要人讀了才有用；測試區只有 gotenberg 是 `InPlaceOrRecreate`，套用的 25m／128Mi 是清單設的 `minAllowed` 下限。
- 查證（2026-12-31，Prometheus 15 天）：gotenberg 記憶體 working set 峰值，正式區 215Mi、測試區 47Mi。
- 決定：
  1. 兩區的 `VerticalPodAutoscaler`、VPA 的本地 schema 與量測文件移除。
  2. gotenberg 兩區用 base 的值：request 50m／256Mi、limit 1 核／1Gi。清單不改，配額不變。
  3. 之後調整資源值：查 Prometheus 實測，以 PR 改清單並過容量門禁。
- 被否決：把測試區固定在 VPA 套用的 25m／128Mi（低於正式區峰值，兩區多一份差異，只省 128Mi）。
- 順序：平台庫 `cluster-deploy` 要等兩區都同步掉 VPA 物件（正式區要晉升）後，才能移除 VPA controller 與 CRD，否則同步會因找不到 CRD 而失敗。
- 重新引入前先看：自動套用曾使 LiteLLM 冷啟動 OOM、embedding 的 request 被調高到排不進配額、資料層 limit 被等比例縮放。

## D50 smoke test 把網域解析不到算「未驗證」，不算退步

- 狀態：已採用（2026-12-31）
- 背景：`chepb.gov.tw` 次要 DNS 的 DNSSEC 簽章過期，會驗簽章的解析器時好時壞。smoke test 從公網網址打 prod，解析失敗會被判成退步並自動回退好的版本。
- 決定：只有名稱解析失敗（`socket.gaierror`）算未驗證，exit 5、不回退。連線被拒、逾時與 HTTP 錯誤仍算退步。同一輪另一項有真的退步時照常回退。
- 被否決：用 `--resolve` 或寫死 IP 繞過 DNS（使用者看到的正是經 DNS 的路徑，IP 換了也不會發現）。

## D51 LiteLLM 改用官方標準映像

- 狀態：提議中（2027-01-02）；等下一個 LTS 版本出來、換上它的版本號並實際啟動驗證後才合併
- 背景：上游 1.111 起只發佈 `ghcr.io/berriai/litellm`，不再發 `litellm-non_root`。目前的 1.108 LTS 公布支援到約 2027-02-10。
- 決定：
  1. 映像換成標準映像，執行帳號改為它的預設 65532。
  2. 移除補裝 npm 的 initContainer：標準映像在建置時已產生 prisma client 與引擎，官方映像本身不帶 npm。
  3. `PYTHONPATH` 寫成 `/etc/litellm-ipv4:/app`，只寫前者會蓋掉 image 的值。
- 待驗：migration initContainer 以 65532 完成、proxy 啟動（1.110 起路由不接受的設定會讓啟動失敗）、主備援與健康檢查路由、系統設定頁新增與修改模型（1.116 起送 `null` 不再清除欄位）、回退到舊映像接上已 migrate 的資料庫。
- 被否決：
  - 直接升到週版：不是 LTS。
  - 在 1.108 換標準映像：該版標準映像以 root 執行，不符 `restricted`。
  - 換成 Bifrost：開源版沒有文件記載的主動健康檢查，應用端的管理 API 呼叫要重寫。
