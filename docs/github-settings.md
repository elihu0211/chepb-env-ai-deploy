---
type: reference
applies-to: 本庫
---

# GitHub 倉庫設定

workflow 依賴、但只能由倉庫管理者設定的項目。

[← 文件索引](README.md)

## 權限模型

```mermaid
---
config:
  look: neo
---
flowchart LR
    ci["ci（PR）"] -->|"唯讀"| t1["GITHUB_TOKEN"]
    am["ci：automerge"] -->|"contents、pull-requests 寫入"| t1
    rel["promote-prod、rollback-prod（手動）"] -->|"contents 寫入"| t1
    ci -->|"read:packages"| t2["GHCR_TOKEN"]
    audit["audit"] --> t2
    rel --> t2
```

`rollback-prod` 用 `GHCR_TOKEN` 讀 backend 映像的 migration（[D40](decisions.md)）。不使用 GitHub App 或其他自訂 secret（[D22](decisions.md)）。

## 觸發

各 workflow 的觸發方式見[首頁的自動化表](../README.md#自動化)。沒有 push 觸發，不使用 `pull_request_target`。

## Secrets 與 variables

Settings → Secrets and variables → Actions。

| 名稱 | 類型 | 必要 | 內容 | 缺少時 |
|------|------|------|------|--------|
| `GHCR_TOKEN` | secret | 是 | classic PAT，`read:packages`，可讀 `ghcr.io/kmenv/chepb-env-ai/*` | 契約與 digest 守門失敗，無法晉升、回退 |
| `PROMOTERS` | variable | 擁有者以外要發版時 | JSON 陣列，例 `["alice","bob"]` | 只有擁有者能晉升、回退 |
| `SMOKE_QA_QUESTION` | variable | 否 | smoke test 問題 | 用程式預設 |
| `SMOKE_QA_TIMEOUT` | variable | 否 | 問答逾時秒數 | 用程式預設 |

倉庫移轉到組織後，`PROMOTERS` 變為必要。倉庫與映像套件同屬一個組織時，可改在套件授權本庫讀取，workflow 會退回使用 `GITHUB_TOKEN`。

## Rulesets

| 對象 | 啟用 | 不可啟用 | 原因 |
|------|------|----------|------|
| tag `prod/*` | 限制更新、限制刪除 | 限制建立 | `GITHUB_TOKEN` 不能列入繞過清單，限制建立會讓晉升與回退失敗 |
| branch `main`（選用） | 限制刪除、禁止 force push | 必須經 PR、必要狀態檢查 | 晉升與 Image Updater 直接推 `main` |

推 `prod/v*` tag 即改變 prod，environment 審核只擋 workflow、擋不了直接推送：本庫寫入權只給可發版的人。

## Environments

| environment | Required reviewers | Deployment branches | 其他 |
|-------------|--------------------|---------------------|------|
| `production` | 至少一位 | 只限 `main` | 僅一位發版者時關閉 Prevent self-review |
| `production-dry-run` | 無 | 只限 `main` | 不在 `production` 留部署紀錄 |

## Repository settings

| 位置 | 設定 |
|------|------|
| General → Pull Requests | 只留 squash merging；開 Automatically delete head branches |
| Actions → General → Workflow permissions | Read repository contents；不勾「允許 Actions 建立與核准 PR」 |
| Actions → General → Fork pull requests | 外部協作者需核准；不傳 secrets 與寫入權杖 |
| Actions → General | 要求 action 以完整 commit SHA 釘選 |

## 自動合併

```mermaid
---
config:
  look: neo
---
flowchart TD
    pr["PR"] --> who{"誰開的"}
    who -->|"人或 agent，帶 automerge 標籤"| a["ci 的 automerge job<br/>ci-ok 通過後 squash"]
    who -->|"Renovate"| r["Renovate 等檢查通過後自行合併<br/>例外見 renovate.jsonc"]
    who -->|"其他"| m["人工合併"]
```

| 項目 | 說明 |
|------|------|
| `main` 沒有必要檢查 | 合併前由合併者確認 `ci-ok`；GitHub 原生 auto-merge 不會等待檢查，勿依賴它 |
| `automerge` 標籤何時讀 | `ci-ok` 通過後讀 PR 的即時標籤，不看事件 payload（`gh pr create --label` 先建 PR 才加標籤）。job 跑完後才加：重跑 `automerge` job；job 開始前拿掉則不合併 |
| Renovate | 需安裝 Renovate GitHub App；`platformAutomerge` 保持關閉（[D30](decisions.md)） |
| workflow 變更 | 改 `.github/workflows/` 的 PR 不加 `automerge` 標籤（[D23](decisions.md)） |

叢集端憑證與 Argo CD 設定見 [argocd-repository.md](argocd-repository.md)。
