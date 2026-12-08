# VPA 就地調整（InPlaceOrRecreate）：量測紀錄

給考慮讓 VPA 自動套用資源值的人。行為結論來自 staging 實測；VPA 與 Kubernetes 升版後需重新驗證。

[← 文件索引](README.md)

## 現行設定

| 環境 | 模式 | 清單 |
|------|------|------|
| staging | 僅 `chepb-gotenberg` 為 `InPlaceOrRecreate`、`RequestsOnly` | [`apps/overlays/staging/vpa/`](../apps/overlays/staging/vpa/vpa.yaml) |
| prod | 全部 `Off`（只出建議） | [`apps/overlays/prod/vpa/`](../apps/overlays/prod/vpa/vpa.yaml) |

VPA 本體由 `cluster-deploy` 管理。

## 行為（量測日 2026-11-04）

| 問題 | 結果 |
|------|------|
| 就地調整是否重啟 | 否；`restartCount`、`startTime` 不變 |
| 未宣告 `resizePolicy` | cpu、memory 皆 `NotRequired` |
| memory 宣告 `RestartContainer` | 調整 memory 會重啟該容器 |
| 能否改變 QoS 類別 | 否；會被拒絕。`RequestsOnly` 下不會觸發 |
| 是否受 ResourceQuota 限制 | 是 |
| 單副本能否就地調整 | 能（updater 預設略過 disruption budget）；做不到才驅逐 |
| 容量門禁是否看得到調整後的值 | 否；門禁讀清單的 requests，調升時可能低估 |

## 建議值的前提

recommender 要能讀到歷史，下列缺一就只靠即時資料：

```mermaid
---
config:
  look: neo
---
flowchart LR
    m["指標標籤名稱與 recommender 參數一致"] --> n["NetworkPolicy 放行到 Prometheus"] --> l["pod 標籤查詢用範圍向量"] --> h["歷史載入成功"]
```

歷史只在啟動時載入一次、不重試。

## 採用判斷

| 工作負載 | 建議 | 原因 |
|----------|------|------|
| `embedding` | 維持 `Off` | requests 是排程與配額依據，推論執行緒綁 CPU |
| parse worker | 維持 `Off` | 批次作業，由尖峰決定資源 |
| 資料層（CNPG、Valkey、SeaweedFS） | 維持 `Off` | 資源值有 operator 或儲存語意 |
| `litellm` | 維持 `Off` | 冷啟動記憶體需求高 |
| 有 HPA 的 `frontend` | 維持 `Off` | 同一指標不可 HPA 與 VPA 並用 |
| `gotenberg`、penalty controller | 可評估 | 無狀態、requests 小、無 HPA |

在 prod 開啟自動套用前：

| 條件 | 理由 |
|------|------|
| prod 的 VPA 由 git 管理且歷史查詢可用 | 建議值才可信 |
| 累積足夠歷史後先以 `Off` 看建議值 | 以 PR 改清單 |
| 容量門禁能處理 live 與清單分岔 | 避免配額低估 |

未驗證：歷史對「負載會變動」的工作負載之建議值影響。
