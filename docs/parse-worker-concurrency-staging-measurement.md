# parse worker 並行數對線上查詢的影響：量測紀錄

給要調整 parse worker 並行上限的人。結論受量測條件限制，條件改變後需重新量測。

[← 文件索引](README.md)

## 量測條件

| 項目 | 值 |
|------|----|
| 日期、環境 | 2026-11-04，staging |
| 設定 | 並行上限 4、停止寬限 120 秒、解析佇列全程有積壓 |
| 負載 | 法規諮詢查詢（嵌入＋精排），固定到達率 0.3 題／秒，每段 5 分鐘 |
| 分組 | A：worker 滿載時第一個查詢進入；B：縮回 1 個後的對照 |
| 輪數 | 2 輪 |
| 原始資料 | [parse-worker-concurrency-requests.csv](data/parse-worker-concurrency-requests.csv) |

## 結果

| 組 | n | 成功率 | P50（秒） | P95（秒） |
|----|---|--------|-----------|-----------|
| A，縮回前（多個 worker） | 103 | 86.4% | 30.8 | 77.1 |
| A，縮回後（1 個） | 78 | 89.7% | 18.7 | 72.2 |
| B 對照（1 個） | 180 | 88.3% | 18.1 | 81.8 |

| 觀察 | 結論 |
|------|------|
| KEDA 30 秒內把目標副本降為 1，pod 約 150 秒後才消失 | 瓶頸在 pod 停止，不在 KEDA |
| 閘門等待幾乎不變 | 影響來自 CPU 競爭，不是排隊 |
| 暫態期間 P50 高約 65–70% | 可信 |
| P95 差異在雜訊內 | 不可據以判斷 |
| 暫態只發生在閒置後的第一批查詢 | 頻率低，但發生時使用者有感 |

## 量測後的變更

```mermaid
---
config:
  look: neo
---
flowchart LR
    q["有人查詢"] --> k["KEDA 縮減 parse worker"] --> term["SIGTERM"] --> batch["做完目前批次與檢查點"] --> exit["結束（閒置者立即結束）"]
```

| 項目 | 現行來源 |
|------|----------|
| worker 收到 SIGTERM 後在批次邊界停止 | 程式碼庫 |
| 停止寬限期與其依據 | [`apps/base/parse-worker/common/deployment.yaml`](../apps/base/parse-worker/common/deployment.yaml) |
| 各區並行上限 | `apps/overlays/<env>/kustomization.yaml` 的 ScaledObject patch |
| 通道拆分與配額推導 | [D11、D12](decisions.md) |

上述變更後尚未以相同方法重新量測，表中的暫態時間不代表現行行為。

## 調高上限前

| 步驟 | 判準 |
|------|------|
| 在 staging 以相同負載重測，至少 3 輪 | 暫態 P50 可接受 |
| 通過容量門禁 | `check-*-quota-headroom.py` |
| 考慮 prod 節點較小 | staging 結果不可直接外推；上線後觀察 CPU 壓力 |
