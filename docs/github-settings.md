---
type: reference
applies-to: staging, prod
---

# GitHub 倉庫設定：secrets、CI App、ruleset、environment

workflow 依賴、但只能由人在倉庫設定的項目。workflow 不假設它們存在，缺了就失去對應的保護或功能（缺項時的症狀見各列）。

倉庫是公開的，所以 workflow 只由 push 到 `main`、手動（`workflow_dispatch`）觸發，`ci` 另外接受 `pull_request`；不使用 `pull_request_target`；用到 secrets 或寫入權限的 workflow（`reseal-secrets`、`promote-prod`、`rollback-prod`、`audit`）不接受 fork 的 PR，預設權限是 `contents: read`。

## Secrets

Settings → Secrets and variables → Actions → Repository secrets。

| secret | 用在 | 內容 |
|--------|------|------|
| `CI_APP_ID` | `reseal-secrets`、`promote-prod`、`rollback-prod` | CI App 的 Client ID（App 設定頁；`actions/create-github-app-token` 的 `client-id`） |
| `CI_APP_PRIVATE_KEY` | 同上 | CI App 的 private key（`.pem` 全文） |
| `GHCR_TOKEN` | `ci` 的契約與 digest 守門、`audit`、`promote-prod` | classic PAT，scope `read:packages`，對 `ghcr.io/kmenv/chepb-env-ai/*` 有讀權。倉庫轉到 KMENV 後可改在各套件 Settings → Manage Actions access 授權本庫讀取，刪掉這個 secret（workflow 退回用 `GITHUB_TOKEN`） |
| `APP_REPO_TOKEN` | `promote-prod` | 讀程式碼庫 `KMENV/chepb-env-ai` 掃描豁免檔（`.trivyignore`、`security/vex/chepb.openvex.json`）的權杖：fine-grained PAT，resource owner 選 KMENV、只選該倉庫、Contents 唯讀 |
| `SOPS_AGE_KEY` | `reseal-secrets` | age 私鑰全文（兩區同一把，[reseal-prod-secret.md](reseal-prod-secret.md)） |
| `SEALED_SECRETS_CERT_PROD` | `reseal-secrets` | prod sealed-secrets controller 的公鑰憑證（不是機密） |

Repository variables（選填）：`PROMOTERS`（JSON 陣列，例如 `["alice","bob"]`：除了倉庫擁有者以外，誰能執行 `promote-prod`／`rollback-prod`；倉庫轉到組織後必設，因為擁有者是組織、沒有人的 actor 等於它）、`SMOKE_QA_QUESTION`、`SMOKE_QA_TIMEOUT`（[promote-prod.md](promote-prod.md)）。

## CI App

一個只裝在本庫的 GitHub App（Settings → Developer settings → GitHub Apps）。用 App 的權杖而不是 `GITHUB_TOKEN`，是因為 `GITHUB_TOKEN` 推的 commit、tag 與開的 PR 不會觸發其他 workflow（晉升 PR 的 `ci`、封裝 commit 的 `ci` 都會落空）。

| 權限 | 等級 | 為什麼 |
|------|------|--------|
| Contents | Read and write | 推 `promote-prod/*` 分支、`main` 的封裝 commit、`prod/*` tag，建 Release |
| Pull requests | Read and write | 開晉升 PR、設 auto-merge、關閉 dry-run 的 PR |
| Checks、Commit statuses | Read | `promote-prod` 等晉升 PR 的必要檢查（`gh pr checks`）；沒有這兩項會一直讀到「還沒有檢查」 |
| Metadata | Read | 預設 |

權杖一小時過期；晉升流程每個階段各換一次。App 要加進下面兩個 ruleset 的繞過清單。

## Ruleset

Settings → Rules → Rulesets。

**`main`（branch）**

- 必要檢查：`ci-ok`（不勾「Require branches to be up to date before merging」：Image Updater 隨時推 `main`，勾了晉升 PR 的 auto-merge 會一直被打斷）。
- 要求 PR 合併；合併方式只留 squash；禁止 force push 與刪除。
- 繞過清單：Image Updater 用的 deploy key（staging 寫回 `main`）、CI App（封裝 commit、晉升 PR 的 auto-merge）、倉庫管理員（緊急修復）。
- 缺必要檢查：`gh pr merge --auto` 設不了 auto-merge，`promote-prod` 在第 4 步失敗；Renovate 的 platformAutomerge 會在檢查跑完前合併。

**`prod/*`（tag）**

- 限制建立：只允許 CI App（繞過清單只放它）；限制更新、限制刪除（既有的 `prod-tags-immutable`）。
- prod 追最高版本的 `prod/v*` tag（[decisions.md](decisions.md) D5），所以誰能建這個 tag，誰就能決定 prod 跑什麼：不能讓 Image Updater 的 deploy key 或一般寫入者建立。

## Repository settings

- General → Pull Requests：開 Allow auto-merge、Automatically delete head branches；只留 Allow squash merging。
- Actions → General：Workflow permissions 選 Read repository contents；不勾 Allow GitHub Actions to create and approve pull requests；Fork pull request workflows 選 Require approval for all outside collaborators，並關閉對 fork 傳送寫入權杖與 secrets；開 Require actions to be pinned to a full-length commit SHA（workflow 的 action 全部以 SHA 釘選，Renovate 負責升版）。

## Environment

Settings → Environments。

| environment | 設定 |
|-------------|------|
| `production` | Required reviewers（至少一位）；Deployment branches 限 `main`。`promote-prod` 與 `rollback-prod` 的實際執行都綁它，部署紀錄也在這裡 |
| `production-dry-run` | 不設審核；Deployment branches 限 `main`。dry-run 用它，不在 `production` 留假的部署紀錄 |

## Argo CD 與叢集端

叢集端的設定（repository Secret、deploy key、AppProject 的 `sourceRepos`、映像拉取憑證）不在這份：見 [argocd-repository.md](argocd-repository.md)。
