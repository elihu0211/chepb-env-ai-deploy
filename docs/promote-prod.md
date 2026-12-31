---
type: how-to
applies-to: prod
---

# 晉升到 prod 與回退

給 prod 的發版者。需要本庫寫入權、`production` environment 的核准權（[github-settings.md](github-settings.md)）與可讀 prod 的 kube context。

[← 文件索引](README.md)

prod 的 `chepb-root` 與工作負載都追最高版本的 `prod/vX.Y.Z` tag：**建 tag 即上線**，`main` 上的改動要經晉升才進 prod（[D5、D6](decisions.md)）。

## 流程一覽

```mermaid
---
config:
  look: neo
---
sequenceDiagram
    autonumber
    actor P as 發版者
    participant W as promote-prod
    participant G as 本庫
    participant A as Argo CD (prod)
    P->>W: 手動執行並核准
    W->>W: 完整 ci
    W->>W: staging 映像解析成 digest、契約實檢
    W->>W: smoke test 基準
    W->>W: 晉升 commit，建置與部署門禁
    W->>G: atomic push main 與 tag
    G-->>A: 新的最高版本 tag
    W->>G: 建 GitHub Release
    A->>A: 拉映像、滾動更新、確認換好
    W->>A: 等新版換好，再跑 smoke test
    alt 退步
        W->>G: 建回退 tag
    else 等不到新版換好
        W-->>P: 紅燈：未驗證到新版
    else 通過
        W-->>P: 完成
    end
```

| 階段 | 內容 | 失敗時 |
|------|------|--------|
| `ci` | 對要發的 commit 跑與 PR 相同的完整檢查 | 停止，prod 不變 |
| 準備 | staging 的 tag 解析成 `<tag>@<digest>`（整個 run 只解析一次）；映像與 prod 讀取的目錄都沒變就結束 | 停止，prod 不變 |
| 契約實檢 | 清單是否滿足要發的 backend 映像；映像是否包含 prod 已套用的 migration，並列出這次新增的 | 停止，prod 不變 |
| 基準 | 記錄 prod 現況的 smoke test 結果 | 不阻擋 |
| 晉升 commit | 以最新 `main` 寫入 `images:` 與版本標籤，在 job 內跑 `validate-kustomize.sh` 與 `run-deploy-gates.sh` | 停止，prod 不變 |
| 推送 | `main` 與 tag 一次 atomic push；`main` 已前進就從新的 `main` 重做並重驗（次數有上限） | 停止，prod 不變 |
| Release | 記錄上一版、來源 commit、映像 digest、欄位型態提醒 | 只警告 |
| smoke test | 等新版換好才驗，見[晉升後 smoke test 與自動回退](#晉升後-smoke-test-與自動回退) | 退步就自動回退；等不到新版就紅燈 |

晉升 commit 直接進 `main`，`GITHUB_TOKEN` 推的 commit 不觸發 `ci`，所以 job 內的門禁就是它的驗證。

## 誰能執行

| 層 | 限制 |
|----|------|
| 分支 | 只能從 `main` 執行 |
| 執行者 | 倉庫擁有者，或 repository variable `PROMOTERS` 列出的人 |
| 核准 | environment `production` 的 required reviewers |
| tag | ruleset 禁止更新與刪除 `prod/*`；建立不限身分，所以本庫寫入權就是發版權（[D22](decisions.md)） |

## 名稱與版號

| 用在 | 名稱 |
|------|------|
| 目錄、tag 前綴、Argo CD Application | `prod` |
| GitHub environment | `production`；dry-run 用 `production-dry-run` |
| 環境之間移動版本 | 晉升（promote） |
| release | 版本 tag 與它的 GitHub Release |

| 動作 | 新版號 | 建在哪個 commit |
|------|--------|-----------------|
| 晉升 | minor 加一、patch 歸零 | 晉升 commit |
| 回退 | 最高版本的 patch 加一 | 要回去的舊 commit |
| hotfix | 最高版本的 patch 加一 | 只含該修正的新 commit |

tag 不移動、不刪除、不重用。規則實作在 [`prod_tags.py`](../ci/release/prod_tags.py)。

## 晉升

### 執行前確認

| 檢查 | 方法 |
|------|------|
| staging 已就緒 | `scripts/ops/check-staging-ready.sh context envcite-staging` |
| 要發的清單通過檢查 | `main` 上最近合併的 PR `ci-ok` 為綠 |
| 要發的映像 | `apps/overlays/staging/kustomization.yaml` 的 `images:` |
| 映像通過掃描 | 程式碼庫 `main` 最新的 `ci` run 全綠（含 `build / container-scan`） |
| 是否含破壞性 migration | [dry-run](#dry-run) 的 log 會列出；有就先確認備份，退步時不會自動回退（[回退安全](#回退安全)） |
| 是否含第三方元件的不可逆遷移 | 有就先確認備份並取消 `auto_rollback`（[回退安全](#回退安全)） |
| 是否含欄位型態變更 | 見[欄位型態變更](#欄位型態變更)；可先做 [dry-run](#dry-run) |

### 執行

Actions → `promote-prod` → Run workflow（分支 `main`），核准。或：

```bash
gh workflow run promote-prod.yml --ref main
```

| 輸入 | 預設 | 用途 |
|------|------|------|
| `dry_run` | 關 | 只驗證，不推送 |
| `auto_rollback` | 開 | smoke test 退步時自動回退 |

### 完成後驗證

Releases 有新的 `prod/vX.Y.Z`，Deployments 的 `production` 有紀錄，且下列 Application 皆 `Synced`、`Healthy`、`REV` 為新 tag 的 commit：

```bash
kubectl --context twcc-prod -n argocd get application chepb-root chepb-apps-prod chepb-infrastructure-prod langfuse-prod-helm \
  -o custom-columns=NAME:.metadata.name,REV:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
```

## 掃描把關在哪裡

`promote-prod` 不掃描映像（[D22](decisions.md)）。

| 對象 | 誰掃、何時 | 判準與豁免 | 擋什麼 |
|------|------------|------------|--------|
| 自建映像與 Keycloak | 程式碼庫 `build / container-scan`，新映像加 tag 之前（[D25、D26](decisions.md)） | CRITICAL／HIGH、有修復版本者；豁免在程式碼庫 | 不加 tag，staging 收不到 |
| 第三方映像、Keycloak | 本庫 `audit`，每週與手動 | CRITICAL／HIGH、有修復版本者；本庫無 CVE 豁免 | 只警告；掃不起來才紅燈 |
| 清單設定 | 本庫 `ci` 的 trivy 設定掃描 | CRITICAL／HIGH；豁免只走 `ci/security/trivy-ignore.rego` | `ci` 紅燈 |

範圍限制：`audit` 排除自建映像（清單在 [`list-deployed-images.sh`](../ci/scripts/list-deployed-images.sh)），建置後才揭露的 CVE 要到下次重建才看得到。

## 晉升後 smoke test 與自動回退

實作：[`smoke_prod.py`](../ci/release/smoke_prod.py)（檢查與判定）、[`verify-prod-promotion.sh`](../ci/release/verify-prod-promotion.sh)（時序與回退）。理由見 [D18、D20、D41](decisions.md)。

檢查之前先等新版換好：Argo CD 同步的最後，叢集內的 Job（[`rollout-verify`](../apps/base/rollout-verify/job.yaml)）確認後端、前端與 Keycloak 都已換版，閘道才對 `GET /-/release/<版本>` 回 204（[`httproute-release.yaml`](../apps/overlays/prod/gateway/httproute-release.yaml)）。換版前要先把映像拉進節點，從建 tag 到換好常要十幾二十分鐘。

| 檢查 | 請求 | 通過條件 |
|------|------|----------|
| `frontend` | `GET /` | 200、`text/html` |
| `qa` | `POST /api/v1/citizen-qa/agui` 問一題 | 串流有 `RUN_FINISHED`、無 `RUN_ERROR`、`answered` 非 `false`、答案非空 |

```mermaid
---
config:
  look: neo
---
flowchart TD
    wait["等新版換好，有時限"] --> after["在時間窗內重試檢查"] --> reg{"基準通過、現在失敗？"}
    reg -->|"否"| seen{"等到新版換好了？"}
    seen -->|"否"| e5["exit 5，未驗證到新版"]
    seen -->|"是"| all{"全部通過？"}
    all -->|"是"| e0["exit 0"]
    all -->|"否，晉升前就壞"| e3["exit 3，保留新版"]
    reg -->|"是"| auto{"auto_rollback？"}
    auto -->|"否"| e1["exit 1"]
    auto -->|"是"| mig{"舊版接得上資料庫？"}
    mig -->|"否"| e4["exit 4，保留新版，立刻人工處理"]
    mig -->|"是"| rb["回到晉升前的 tag"]
    rb -->|"成功"| e1
    rb -->|"失敗"| e2["exit 2，立刻人工處理"]
```

| exit | 意義 | 處置 |
|------|------|------|
| 0 | 全過 | 無 |
| 1 | 退步；已回退，或已關閉自動回退 | 查 run log 的退步項目，修好再晉升 |
| 2 | 回退失敗，或 smoke test 沒有產出結果 | 立刻執行 `rollback-prod` |
| 3 | 無退步，但有晉升前就失敗的項目 | 修既有故障；新版未在這些項目上驗證 |
| 4 | 退步，但回退會跨過舊版接不上的 migration，所以沒有回退 | [回退跨過 migration](#回退跨過-migration) |
| 5 | 時限內沒等到新版換好，或網域解析不到（請求沒送到 prod）；沒有退步，也沒有回退 | [未驗證到新版](#未驗證到新版) |

| 設定 | 作用 |
|------|------|
| repository variable `SMOKE_QA_QUESTION` | 問答題目 |
| repository variable `SMOKE_QA_TIMEOUT` | 問答逾時秒數 |
| 時序變數 `SMOKE_*_SECONDS` | 等新版換好的時限、重試窗與間隔；預設值在 `verify-prod-promotion.sh` |

結果檔 `smoke-*.json` 在 run 的 artifact `promote`。`qa` 是真實的 LLM 請求，受公民問答限流；User-Agent 為 `chepb-release-smoke/1.0`，可在日誌與 Langfuse 過濾。

限制：

- 等待期間 `promote-prod` 佔著 `production` 的 concurrency group，`rollback-prod` 會排隊。要立刻手動回退，先取消這個 run。
- 新版卡在滾動更新時，Argo CD 要等這次同步結束才會改追回退 tag（後端最久一小時）。急的話先執行 `argocd app terminate-op chepb-apps-prod`。
- 只確認後端、前端與 Keycloak 換好。解析 worker、embedding 等其他工作負載看 Application 狀態。

對 staging 試跑檢查：

```bash
python3 ci/release/smoke_prod.py run --out smoke.json --base-url <網址>
```

### 未驗證到新版

log 出現「網域解析不到」時，先確認網域的 DNS 恢復（`dig <prod 網域> +short`），再照下面的指令補驗。

prod 可能還在換版，也可能卡住。先看這次同步停在哪裡：

```bash
kubectl --context twcc-prod -n argocd get application chepb-apps-prod -o jsonpath='{.status.operationState.phase}{"  "}{.status.operationState.message}{"\n"}'
```

| 狀態 | 意義 | 處置 |
|------|------|------|
| `Running`，等 `chepb-prefetch-images` | 映像還在下載，舊版照常服務 | 等它完成，再補驗 |
| `Running`，等 Deployment 或 StatefulSet | 滾動更新中，或新 pod 起不來 | 看該 pod 的事件與 log；起不來就執行 `rollback-prod` |
| `Failed`，`chepb-rollout-verify` 未成功 | 後端、前端或 Keycloak 沒換完；會自動重試 | 看該 Job 的 log 指出哪一個，同上 |
| `Succeeded` | 已換好，只是超過時限 | 補驗 |

補驗只打公網。它不會自動回退，失敗就執行 `rollback-prod`：

```bash
uv run --no-project --with pyyaml python ci/release/smoke_prod.py wait-release --release vX.Y.Z --timeout 3600
```

```bash
uv run --no-project --with pyyaml python ci/release/smoke_prod.py run --out smoke.json --attempts 5
```

## 回退

回退是 roll-forward：在舊 commit 上建更高版號的 tag，既有 tag 不動。

```mermaid
---
config:
  look: neo
---
flowchart LR
    v3["v0.3.0<br/>內容 A"] --> v4["v0.4.0<br/>內容 B"] --> v41["v0.4.1<br/>回到內容 A"] --> v5["v0.5.0<br/>下次晉升"]
```

版號為示意。

| 步驟 | 做法 |
|------|------|
| 1. 看現有版本 | `git ls-remote --tags origin 'refs/tags/prod/v*'` |
| 2. 試算 | Actions → `rollback-prod`，勾 `dry_run`；核對將建的 tag 與目標，以及能不能跨過 migration |
| 3. 確認舊映像還在 | `git show <目標 tag>:apps/overlays/prod/kustomization.yaml`，每個 digest 可用 `crane digest` 取得 |
| 4. 執行 | 取消 `dry_run`，核准 |
| 5. 驗證 | 同[完成後驗證](#完成後驗證) |

| `to` 輸入 | 回到 |
|-----------|------|
| 留空 | 目前內容所屬晉升的前一次晉升（含 hotfix）；連按兩次就再往前一版 |
| `prod/vX.Y.Z` | 指定版本 |

`db_revision` 平常留空，只在[由人降過資料庫](#回退跨過-migration)之後填。

回退不重跑掃描與門禁（回到的是發過的內容），並建對應的 GitHub Release。workflow 無法使用時，可在目標 commit 手動建更高版號的 tag 並推送；這樣不會比對 migration，先自己確認。

### 回退安全

回退只退映像與清單，**資料庫不退**。`rollback-prod` 與自動回退在建 tag 之前，先比對目標版本與 prod 已套用的 migration（[`migration_gate.py`](../ci/release/migration_gate.py)，[D40](decisions.md)）：

| 回退會跨過 | 結果 |
|------------|------|
| 沒有 migration | 照常回退 |
| 只新增的 migration | 照常回退；舊版不升級資料庫，直接跑在較新的 schema 上 |
| 破壞性 migration（檔內標了 `expand-contract-exempt`） | 擋下，不建 tag |
| 任何 migration，而目標版本還沒有 `run_migrations.py`（`prod/v0.143.0` 與更早） | 擋下，不建 tag：這些版本遇到較新的資料庫起不來，舊 tag 也改不了 |

比對不到的情況要由人判斷：

| 情況 | 處置 |
|------|------|
| 第三方元件的資料庫遷移（如 Keycloak 升版，[D27](decisions.md)） | 只能往前，退版要一併還原資料庫。晉升時取消 `auto_rollback`，並先確認有可還原的備份（[restore-postgres.md](restore-postgres.md)） |
| migration 用原生 SQL 刪改結構，卻沒有標記 | 程式碼庫的檢查看不到原生 SQL，審查時要求補標記 |

### 回退跨過 migration

被擋下時 prod 沒有變。能往前修就晉升修正版，不要降資料庫；一定要回退才照下表做。降版只能用目前（較新）的映像執行，舊映像沒有那幾支 migration 的檔案。

| 步驟 | 做法 |
|------|------|
| 1. 讀 migration | 錯誤訊息列出會跨過的 revision 與要降到哪一版。在程式碼庫讀它們的 `downgrade()`：哪些資料回不來、新版程式在降版後還能不能服務 |
| 2. 備份 | 確認有可還原的備份（[restore-postgres.md](restore-postgres.md)） |
| 3. 降版 | 執行下方指令；用 session 連線，交易層的連線池不能跑 migration |
| 4. 回退 | 立刻執行 `rollback-prod`，`db_revision` 填降到的 revision。中間若有新版 pod 重啟，會把 migration 再套用一次，要從步驟 3 重來 |

```bash
kubectl --context twcc-prod -n chepb exec deploy/chepb-backend -c backend -- \
  sh -c 'DATABASE_URL="$DATABASE_SESSION_URL" alembic downgrade <revision>'
```

## hotfix

只上某一項修正、不帶 staging 其餘內容時手動做（[D29](decisions.md)）。

```mermaid
---
config:
  look: neo
---
flowchart LR
    fix["修正先經 PR 進 main"] --> br["從上線中的 tag 開分支<br/>只帶需要的檔案"] --> gate["部署門禁與渲染比對"] --> tag["推分支，建 patch 版 annotated tag"]
```

| 步驟 | 指令或判準 |
|------|------------|
| 帶入檔案 | `git checkout <main 的 commit> -- <檔案>` |
| 驗證 | `bash ci/scripts/run-deploy-gates.sh`；與上線 tag 的渲染差異只有預期資源 |
| 推送前 | 遠端沒有更高的 `prod/v*`；目標 commit 與遠端分支一致 |
| 上線 | `git tag -a prod/vX.Y.Z <commit> -m "hotfix: …"` 後推送 tag（即上線，不能撤） |

| 性質 | 說明 |
|------|------|
| 版本標籤 | 維持基底晉升的版本 |
| Release | 不自動建立 |
| 回退 | hotfix 本身算一次晉升，可回到它 |
| 下次晉升 | 以最新 `main` 為底；修正沒在 `main` 就會被退掉 |

## 目前上線版本

Argo CD 只記錄 commit SHA，版本看資源標籤 `app.kubernetes.io/version`（[D9](decisions.md)）：

```bash
kubectl --context twcc-prod -n chepb get deploy -L app.kubernetes.io/version
```

標籤由晉升寫入 `apps/overlays/prod/version/`，只標在資源 metadata，不重啟 Pod。回退後顯示被回到的版本。

## 欄位型態變更

欄位型態改變（例如環境變數 `value` 改 `valueFrom`），且該欄位曾被其他控制器寫入時，server-side apply 不會移除遺留值，整個 Application 同步失敗（[D10](decisions.md)）。`promote-prod` 在 run log 與 Release 列出型態改變的欄位（[`field-type-changes.py`](../ci/release/field-type-changes.py)，只提醒）。

| 順序 | 動作 |
|------|------|
| 1 | PR 在該資源加 annotation `argocd.argoproj.io/sync-options: Replace=true`（CRD 與 Namespace 不適用） |
| 2 | 晉升 |
| 3 | 下一個 PR 移除 annotation |

## dry-run

| 項目 | `promote-prod` | `rollback-prod` |
|------|----------------|-----------------|
| 需要核准 | 否 | 否 |
| 執行內容 | `ci`、digest 解析、契約實檢、基準、晉升 commit 與門禁、`git push --dry-run` | 計算目標、比對 migration |
| 輸出 | 將推送的 diff、tag、Release 內容 | 將建的 tag、commit、版本標籤 |
| 寫入 | 無 | 無 |

## 疑難排解

| 症狀 | 原因 | 處置 |
|------|------|------|
| 契約實檢失敗 | 清單不滿足新 backend 映像 | 先合併修清單的 PR，再晉升 |
| `缺少正式區已套用的 revision` | 程式碼庫刪掉或改名了 prod 已套用的 migration | 補回檔案；要撤銷就新增一支反向的 migration，再晉升 |
| `回退會跨過 … 支 migration` | 目標版本接不上 prod 現在的資料庫 | [回退跨過 migration](#回退跨過-migration) |
| `無法比對 migration` | 讀不到 backend 映像，或 `GHCR_TOKEN` 無讀權 | 確認 token 與映像還在，重跑 |
| 解析 digest 失敗 | tag 不在 registry，或 `GHCR_TOKEN` 無讀權 | 確認 token；等 Image Updater 換到存在的 tag |
| 晉升 commit 的門禁失敗 | `main` 的清單與要發的映像不相容 | 依 `run-deploy-gates` 輸出修正後重跑 |
| 推送被拒且 `main` 沒有前進 | ruleset 要求 PR 或必要檢查，或寫入權限被政策限制 | 依 [github-settings.md](github-settings.md) 修正 |
| `main` 一直前進，重試用完 | Image Updater 持續寫入 | 稍後重跑 |
| 推送被拒，tag 已存在 | 有人建了更高版本 | 確認該 tag 是預期的，重跑 |
| `未驗證到新版`（exit 5） | 時限內沒換好版，或網域解析不到 | [未驗證到新版](#未驗證到新版) |
| `qa` 失敗 | `RUN_ERROR` 為上游逾時或斷路器；`429` 為限流 | 修上游，或稍後再試 |
| 有 tag、沒有 Release | Release 建立失敗 | `gh release create <tag> --verify-tag --notes-file <檔案>` |
| Argo CD 沒換版 | tag 名稱不是 `prod/vX.Y.Z` | `argocd app get chepb-apps-prod` 看解析到的 revision |
