# Argo CD 站台 overlay

`k8s/argocd/` 的 ApplicationSet 把 staging 與 prod 兩個環境寫在同一份 list generator 裡，本身沒有「這是哪個實體叢集」的維度。每個實體叢集各自跑一套獨立的本地 Argo CD，不跨叢集部署；本目錄的 overlay 把 `elements` 換成該站台要跑的環境，並讓 `chepb-root` 的 `source.path` 指回自己。

[← infra](../../README.md)

| 站台 | 目錄 | 跑的環境 | 叢集容量 profile |
|------|------|----------|------------------|
| 測試區（staging-server） | `staging-server/` | `staging`（`chepb-staging`、`langfuse`） | [`../capacity/staging-server.yaml`](../capacity/staging-server.yaml) |
| 正式區（TWCC） | `twcc/` | `prod`（`chepb`、`langfuse-prod`） | [`../capacity/twcc-prod.yaml`](../capacity/twcc-prod.yaml) |

- 兩個 overlay 對稱且互斥；新增站台時複製其中一份，換掉 env 與 `source.path` 即可。
- 只屬於單一站台的 Application（各站的 Langfuse）放在該站目錄，由 overlay 的 `resources` 引入，不放進共用的 `argocd/` 再用 `$patch: delete` 剔除；`argocd-clusters/*/application-*.yaml` 與 `argocd/` 同受 AppProject 白名單門禁檢查。
- 每個站台的 repo 憑證 SealedSecret（`gitlab-chepb-repo-sealedsecret.yaml`）各自一份，不共用。
- overlay 放在 `argocd/` 的平行目錄而非子目錄：kustomize 不允許 overlay 位於自己 base 的子目錄（root-cycle 偵測）。
- 平台控制面（CNI、cert-manager 等）由獨立部署庫 `cluster-deploy` 管轄，本目錄只管業務應用。
