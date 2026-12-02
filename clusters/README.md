# Argo CD 物件（依環境）

本庫在各環境叢集的 Argo CD 物件。`base/` 是兩個環境共用的 app-of-apps（`chepb-root`、AppProject `chepb`、ApplicationSet `chepb-apps`／`chepb-infrastructure`），租戶隔離基線見 [`base/README.md`](base/README.md)。`base/` 的 ApplicationSet 把 staging 與 prod 兩個環境寫在同一份 list generator 裡；每個環境在自己的叢集各跑一套本地 Argo CD，不跨叢集部署。環境 overlay 把 `elements` 換成該環境，並讓 `chepb-root` 的 `source.path` 指回自己。

[← chepb-deploy](../README.md)

| 環境 | 目錄 | 叢集位置 | 跑的 namespace | 叢集容量 profile |
|------|------|----------|----------------|------------------|
| staging | `staging/` | staging-server | `chepb-staging`、`langfuse` | [`../capacity/staging-server.yaml`](../capacity/staging-server.yaml) |
| prod | `prod/` | TWCC | `chepb`、`langfuse-prod` | [`../capacity/twcc-prod.yaml`](../capacity/twcc-prod.yaml) |

- 兩個 overlay 對稱且互斥；新增環境時複製其中一份，換掉 env 與 `source.path` 即可。
- 只屬於單一環境的 Application（各環境的 Langfuse）放在該環境目錄，由 overlay 的 `resources` 引入，不放進 `base/` 再用 `$patch: delete` 剔除；`clusters/*/application-*.yaml` 與 `base/` 同受 AppProject 白名單門禁檢查。
- repository 憑證（Argo CD 讀本庫的 deploy key）是人在叢集端建的 Secret，不進 git（[`../docs/argocd-repository.md`](../docs/argocd-repository.md)）。
- **本庫的 git URL 每個環境只在 `<env>/git-source.yaml` 寫一次**（staging 走 `ssh.github.com:443` 的 SSH，叢集出口不放行 22；prod 是公開倉庫的 `https://`，免憑證；各自對應該叢集認得的形式）。`base/` 對應欄位（`chepb-root`、兩個 ApplicationSet、AppProject `chepb` 的 `sourceRepos.0`）一律留空字串，由環境 overlay 套用 [`components/git-source`](../components/git-source/kustomization.yaml) 灌入；各環境目錄裡的 Langfuse Application 同樣由該環境 overlay 的 replacement 灌入。`ci/scripts/check-argocd-source-repos.py` 驗渲染結果（[`../docs/decisions.md`](../docs/decisions.md) D17）。
- 環境 overlay 與 `base/` 平行而非放在它底下：kustomize 不允許 overlay 位於自己 base 的子目錄（root-cycle 偵測）。
- 平台控制面（CNI、cert-manager 等）由獨立部署庫 `cluster-deploy` 管轄，本目錄只管業務應用。
- `repoURL` 一律是本庫（來自該環境的 `git-source.yaml`，見上）。staging 追 `main`；prod 的 `chepb-root` 與工作負載追最高版本的 `prod/v*` tag（`targetRevision: v*`、`tagPrefix: prod/`，[`../docs/decisions.md`](../docs/decisions.md) D5），`clusters/prod/` 的改動也要等晉升才生效。
- `chepb-root` 屬 `default` project，能建立哪些資源種類見 [`../AGENTS.md`](../AGENTS.md#safety) 的 Safety。
- `staging/image-updater.yaml`：Argo CD Image Updater 把新映像寫回 `apps/overlays/staging`。prod 不用 Image Updater，映像經晉升進 prod（[`../docs/promote-prod.md`](../docs/promote-prod.md)）。憑證見 [`../docs/argocd-repository.md`](../docs/argocd-repository.md)。
