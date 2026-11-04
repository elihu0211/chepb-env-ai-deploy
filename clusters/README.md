# Argo CD 站台

本庫在各叢集的 Argo CD 物件。`base/` 是兩站共用的 app-of-apps（`chepb-root`、AppProject `chepb`、ApplicationSet `chepb-apps`／`chepb-infrastructure`），租戶隔離基線見 [`base/README.md`](base/README.md)。`base/` 的 ApplicationSet 把 staging 與 prod 兩個環境寫在同一份 list generator 裡，本身沒有「這是哪個實體叢集」的維度。每個實體叢集各自跑一套獨立的本地 Argo CD，不跨叢集部署；站台 overlay 把 `elements` 換成該站台要跑的環境，並讓 `chepb-root` 的 `source.path` 指回自己。

[← chepb-deploy](../README.md)

| 站台 | 目錄 | 跑的環境 | 叢集容量 profile |
|------|------|----------|------------------|
| 測試區（staging-server） | `staging-server/` | `staging`（`chepb-staging`、`langfuse`） | [`../capacity/staging-server.yaml`](../capacity/staging-server.yaml) |
| 正式區（TWCC） | `twcc/` | `prod`（`chepb`、`langfuse-prod`） | [`../capacity/twcc-prod.yaml`](../capacity/twcc-prod.yaml) |

- 兩個 overlay 對稱且互斥；新增站台時複製其中一份，換掉 env 與 `source.path` 即可。
- 只屬於單一站台的 Application（各站的 Langfuse）放在該站目錄，由 overlay 的 `resources` 引入，不放進 `base/` 再用 `$patch: delete` 剔除；`clusters/*/application-*.yaml` 與 `base/` 同受 AppProject 白名單門禁檢查。
- 每個站台的 repo 憑證 SealedSecret（`gitlab-chepb-repo-sealedsecret.yaml`）各自一份，不共用。
- 站台 overlay 與 `base/` 平行而非放在它底下：kustomize 不允許 overlay 位於自己 base 的子目錄（root-cycle 偵測）。
- 平台控制面（CNI、cert-manager 等）由獨立部署庫 `cluster-deploy` 管轄，本目錄只管業務應用。
- Application／ApplicationSet 一律追本庫 `main`（`repoURL` 來自 [`components/git-source`](../components/git-source/git-source.yaml)）。staging-server 已從本庫同步；TWCC 的 `chepb-root` 仍追程式碼庫，`twcc/` 在切換前不生效。
- `chepb-root` 屬 `default` project，能建立哪些資源種類見 [`../AGENTS.md`](../AGENTS.md#safety) 的 Safety。
- `staging-server/image-updater.yaml`：Argo CD Image Updater 把新映像寫回 `apps/overlays/staging`，憑證見 [`../docs/argocd-repository.md`](../docs/argocd-repository.md)。
