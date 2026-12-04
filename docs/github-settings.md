---
type: reference
applies-to: staging, prod
---

# GitHub 倉庫設定：secret、ruleset、environment

workflow 依賴、但只能由人在倉庫設定的項目。workflow 不假設它們存在，缺了就失去對應的保護或功能（缺項時的症狀見各列）。

CI 只需要**一個 secret（`GHCR_TOKEN`）**，不需要 GitHub App、組織 owner 設定或其他自訂 secret（[decisions.md](decisions.md) D22）：需要寫入的 `promote-prod`、`rollback-prod` 以內建 `GITHUB_TOKEN` 在 job 內提升為 `contents: write`。

倉庫是公開的，所以 workflow 的觸發只有：`ci` 的 `pull_request`（另有 `workflow_call`，由 `promote-prod` 呼叫）、`audit` 的每週排程與手動（`workflow_dispatch`）、`promote-prod` 與 `rollback-prod` 的手動；沒有 workflow 因 push 觸發，也不使用 `pull_request_target`。用到寫入權限的 workflow（`promote-prod`、`rollback-prod`）只能手動觸發，預設權限是 `contents: read`。

## Secrets

Settings → Secrets and variables → Actions → Repository secrets。

| secret | 用在 | 內容 |
|--------|------|------|
| `GHCR_TOKEN` | `ci` 的契約與 digest 守門、`audit`、`promote-prod` | classic PAT，scope `read:packages`，對 `ghcr.io/kmenv/chepb-env-ai/*` 有讀權（映像是私有的，部署倉在個人帳號，`GITHUB_TOKEN` 讀不到別的倉庫的套件）。倉庫轉到 KMENV 後可改在各套件 Settings → Manage Actions access 授權本庫讀取，刪掉這個 secret（workflow 退回用 `GITHUB_TOKEN`）。缺它：契約與 digest 守門讀不到映像而紅燈（staging 的映像在 ghcr.io 之後，每個 PR 的 `ci` 都會因此紅燈），晉升解析不了 digest |

不需要、也不要新增（若曾建立可刪）：`CI_APP_ID`、`CI_APP_PRIVATE_KEY`（GitHub App 已不用，App 本身也可移除）、`APP_REPO_TOKEN`（晉升不再掃描，D22）、`SOPS_AGE_KEY`、`SEALED_SECRETS_CERT_PROD`（機密改在本機封裝，[reseal-prod-secret.md](reseal-prod-secret.md)）。

Repository variables（選填）：`PROMOTERS`（JSON 陣列，例如 `["alice","bob"]`：除了倉庫擁有者以外，誰能執行 `promote-prod`／`rollback-prod`；倉庫轉到組織後必設，因為擁有者是組織、沒有人的 actor 等於它）、`SMOKE_QA_QUESTION`、`SMOKE_QA_TIMEOUT`（[promote-prod.md](promote-prod.md)）。

## Ruleset

Settings → Rules → Rulesets。

**`prod/*`（tag，既有的 `prod-tags-immutable`）**

- 限制更新、限制刪除。**不要**限制建立：`promote-prod` 與 `rollback-prod` 以 `GITHUB_TOKEN` 建 tag，它不能列入 ruleset 的繞過清單，限制建立就誰都建不了。
- prod 追最高版本的 `prod/v*` tag（[decisions.md](decisions.md) D5），所以誰能建這個 tag，誰就能決定 prod 跑什麼：現在是「有本庫寫入權的人，加上 staging 的 deploy key」。`production` environment 的 reviewers 與 `PROMOTERS` 只擋 workflow，擋不了直接 `git push` tag，所以寫入權只給信任的人（取捨見 D22）。

**`main`（branch，選配）**

- 只設「Restrict deletions」「Block force pushes」。
- **不要**設「Require a pull request before merging」或「Require status checks to pass」（含 `ci-ok`）：`promote-prod` 與 Image Updater 都是直接推送 `main`，`GITHUB_TOKEN` 不能列入繞過清單，設了 `promote-prod` 會在推送時被拒（run log 印「推送被拒，但 main 沒有前進」，git 的訊息是 `GH013 Repository rule violations`）。
- 代價：沒有必要檢查，Renovate 的 platformAutomerge（`renovate.jsonc` 開頭註解的前提不再成立）可能在 `ci` 跑完前就把 PR 自動合併；合併後 `ci` 不會在 `main` 重跑，`promote-prod` 晉升前才會對要發的 commit 再跑一次。不接受這個風險就把 `renovate.jsonc` 的 `platformAutomerge` 關掉。

## Repository settings

- General → Pull Requests：開 Allow auto-merge（Renovate 的 platformAutomerge 用，晉升不用）、Automatically delete head branches；只留 Allow squash merging。
- Actions → General：Workflow permissions 選 Read repository contents（`promote-prod`、`rollback-prod` 在 job 內以 `permissions: contents: write` 提升，其他 workflow 維持唯讀）；不勾 Allow GitHub Actions to create and approve pull requests（晉升不開 PR）；Fork pull request workflows 選 Require approval for all outside collaborators，並關閉對 fork 傳送寫入權杖與 secrets；開 Require actions to be pinned to a full-length commit SHA（workflow 的 action 全部以 SHA 釘選，Renovate 負責升版）。

## Environment

Settings → Environments。

| environment | 設定 |
|-------------|------|
| `production` | Required reviewers（至少一位；現為倉庫擁有者）；Prevent self-review 關閉（唯一晉升者，開了就無法核准自己觸發的 run）；Allow administrators to bypass 維持預設（[decisions.md](decisions.md) D24）；Deployment branches 限 `main`。`promote-prod` 與 `rollback-prod` 的實際執行都綁它，部署紀錄也在這裡 |
| `production-dry-run` | 不設審核；Deployment branches 限 `main`。dry-run 用它，不在 `production` 留假的部署紀錄 |

## Argo CD 與叢集端

叢集端的設定（repository Secret、deploy key、AppProject 的 `sourceRepos`、映像拉取憑證）不在這份：見 [argocd-repository.md](argocd-repository.md)。
