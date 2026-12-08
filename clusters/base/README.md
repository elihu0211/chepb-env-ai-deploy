# AppProject 權限邊界

給修改 [`appproject-chepb.yaml`](appproject-chepb.yaml) 的人。

[← Argo CD 物件](../README.md)

```mermaid
---
config:
  look: neo
---
flowchart LR
    src["sourceRepos<br/>可從哪裡拉"] --> proj["AppProject chepb"]
    proj --> dst["destinations<br/>可部署到哪裡"]
    proj --> cl["clusterResourceWhitelist<br/>可建哪些叢集級資源"]
    proj --> ns["namespaceResourceWhitelist<br/>namespace 內全開"]
```

| 欄位 | 原則 |
|------|------|
| `sourceRepos` | 本庫由環境 overlay 灌入；外部來源逐一列名 |
| `destinations` | 逐一列出實際使用的 namespace，跨 namespace 項目附註解說明理由 |
| `clusterResourceWhitelist` | 逐項列名，每項能回答「哪個 Application 用、為什麼」 |
| `namespaceResourceWhitelist` | 全開：信任邊界是來源與目的地。逐種類白名單會與 prod tag 上的清單版本錯位，整批同步被拒 |
| 平台級種類（CRD、ClusterRole 等） | 屬 `cluster-deploy` 的 project，本 project 不放行 |
| `orphanedResources` | 只警告；忽略項需註明由哪個控制器產生 |

## namespace 基線

| 項目 | 做法 |
|------|------|
| Pod Security | `enforce: baseline`，`warn`、`audit` 為 `restricted`（由 [`appset-chepb-infrastructure.yaml`](appset-chepb-infrastructure.yaml) 或各 namespace 清單宣告） |
| 網路 | 預設拒絕（`default-deny-all`），再逐條放行 |
