# Argo CD 物件

給修改 Argo CD 設定的人。`base/` 是兩個環境共用的 app-of-apps，`staging/`、`prod/` 只放差異。

[← chepb-env-ai-deploy](../README.md)

## 物件關係

```mermaid
---
config:
  look: neo
---
flowchart TD
    root["Application chepb-root<br/>project: default"] --> proj["AppProject chepb"]
    root --> as1["ApplicationSet chepb-apps"]
    root --> as2["ApplicationSet chepb-infrastructure"]
    root --> lf["Application langfuse（各環境）"]
    root --> iu["ImageUpdater（staging）"]
    as1 --> a1["chepb-apps-&lt;env&gt;<br/>apps/overlays/&lt;env&gt;"]
    as2 --> a2["chepb-infrastructure-&lt;env&gt;<br/>infrastructure/overlays/&lt;env&gt;"]
```

## 環境

| 環境 | 目錄 | 追蹤 | namespace |
|------|------|------|-----------|
| staging | `staging/` | `main` | `chepb-staging`、`langfuse` |
| prod | `prod/` | `prod/v*` 最高版本（`targetRevision: v*`、`tagPrefix: prod/`） | `chepb`、`langfuse-prod` |

每個叢集跑自己的 Argo CD，不跨叢集部署。

## 組成規則

| 規則 | 理由 |
|------|------|
| `base/` 的 list generator 含兩個環境，環境 overlay 以 patch 換成自己那一個 | 結構共用 |
| overlay 讓 `chepb-root` 的 `source.path` 指回自己 | 後續同步持續套用差異 |
| overlay 與 `base/` 平行，不是子目錄 | kustomize 禁止 overlay 位於 base 之下 |
| 只屬單一環境的 Application 放在該環境目錄 | 避免在 base 加了再刪 |
| git URL 只寫在 `<env>/git-source.yaml`；其他欄位留空字串，由 [`components/git-source`](../components/git-source/kustomization.yaml) 灌入 | 單一來源（[D17](../docs/decisions.md)） |
| prod 不用 Image Updater | 映像只經[晉升](../docs/promote-prod.md)進 prod |

## 相關

| 主題 | 位置 |
|------|------|
| AppProject 權限邊界 | [base/README.md](base/README.md) |
| `chepb-root` 的 project 限制 | [AGENTS.md](../AGENTS.md#safety) |
| 讀庫與 registry 憑證 | [argocd-repository.md](../docs/argocd-repository.md) |
| Image Updater 的 tag 規則與限制 | [`staging/image-updater.yaml`](staging/image-updater.yaml) |
| 容量 | [capacity/](../capacity/README.md) |
