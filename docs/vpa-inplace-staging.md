# VPA InPlaceOrRecreate：staging 實測紀錄

[← 文件索引](README.md)

2026-11-04，staging（`chepb-staging`），VPA 1.8.1（cluster-deploy 的 Application `vpa`，官方 chart 0.15.0），k3s v1.36.5。對象是 `chepb-gotenberg`（`apps/overlays/staging/vpa/vpa.yaml`，`InPlaceOrRecreate`、`controlledValues: RequestsOnly`）。prod 的 VPA 全部維持 `Off`，本次未動。

## 結果

| 問題 | 結果 | 依據 |
|------|------|------|
| 就地調整是否不重啟 | 是。requests 50m／256Mi → 25m／128Mi，`restartCount`、`startTime` 不變，pod 未重建 | updater 日誌 `In-place patched pod /resize`、事件 `InPlaceResizedByVPA`、pod 註解 `vpaInPlaceUpdated` |
| `resizePolicy` 未設時 | cpu、memory 預設都是 `NotRequired`，兩者都不重啟 | 同上（gotenberg 未宣告 `resizePolicy`） |
| memory 宣告 `RestartContainer` 時 | 調整 memory 會重啟該容器（`restartCount` 0→1）；cpu 不重啟 | 拋棄式 pod 實測，已刪除 |
| QoS | resize 不能改變 QoS 類別：Burstable 的 pod 把 requests 調到等於 limits 會被拒（`Pod QOS Class may not change`）。`RequestsOnly` 下 limits 不動，requests ≤ limits，所以 VPA 自己不會觸發這個拒絕 | 拋棄式 pod 實測 |
| ResourceQuota | resize 會過 quota 檢查：把 gotenberg cpu 調到 3 被拒（`exceeded quota: chepb-staging-quota`） | `--dry-run=server` |
| 容量門禁 | `check-staging-quota-headroom.py` 讀 manifest 的 requests，看不到 VPA 就地調整後的 live 值；`RequestsOnly` 下 live requests 不會超過 limits，門禁以 requests 推導的 steady 值在 requests 調降時只會偏保守，調升至 limits 時可能低估 | 腳本與 quota 現值（cpu 5.2／7、memory 32.5Gi／40Gi） |

## 發現的問題

1. **recommender 的歷史查詢一直是空的，兩個獨立原因：**
   - cAdvisor 指標在兩區都是 `job="kubelet"`、標籤 `pod`／`container`，VPA 預設（`kubernetes-cadvisor`／`pod_name`／`name`）全對不上。cluster-deploy !39 以三個 flag 修正。
   - `monitoring` 的 `default-deny-ingress` 擋住 kube-system → Prometheus 9090，啟動時 `Cannot get cluster history ... i/o timeout`；recommender 只在啟動時載入一次、不重試。cluster-deploy !43 放行（只匹配官方 chart 的 recommender）。
   - 第三個：載入最後一步用 instant Query 讀 pod 標籤序列，預設 `--metric-for-pod-labels=up{job="kubernetes-pods"}` 不是範圍向量（`expected query to return a matrix`），且兩區沒有該 job、也沒有 `kube_pod_labels`。cluster-deploy !45 改為 `kube_pod_info[8d]` 並指定 `--pod-name-label=pod`、`--pod-namespace-label=namespace`。
   - 在此之前建議值只靠即時資料，prod 的建議值「只累積約一天」即此故。prod 納管時要一併處理（三項 flag＋NetworkPolicy 缺一不可）。
2. gotenberg 的建議值落在 `minAllowed`（25m／128Mi），`uncappedTarget` 為 25m／100Mi：它很閒，這是 `pod-recommendation-min-*` 下限的作用，不是實測下界。
3. updater 在 `InPlaceOrRecreate` 下的 `--in-place-skip-disruption-budget=true`（chart 預設）使單副本也能就地調整，不受 minReplicas 限制；且 in-place 做不到才驅逐。

## 對 prod 的結論

- **機制可用**：就地調整不重啟、過 quota、不改 QoS，行為與官方文件一致。
- **現在不建議在 prod 開自動套用**：
  1. prod 的 VPA 還是沒有 git 來源的 1.0.0 舊安裝，且歷史查詢同樣是空的；要先納管、升到 1.8.x、修歷史查詢，再累積 8 天以上。
  2. 容量門禁讀 manifest 的 requests 當排程真值，VPA 讓 live 值與 manifest 分岔，prod 門禁（`check-prod-quota-headroom.py`）要先決定如何處理。
  3. 歷史教訓（Initial／Auto 使 litellm 冷啟動 OOM、embedding requests 被灌到 quota 邊緣、datastore limits 被等比例縮放）不是就地調整能解決的。
- **不適合 `InPlaceOrRecreate` 的 workload（維持 `Off`）：** `embedding`（requests 是排程與 quota 真值、推論執行緒數綁 CPU）、`parse-worker`（批次、尖峰決定資源）、所有 datastore（CNPG、Valkey、SeaweedFS，requests／limits 是 operator 或儲存語意）、`litellm`（冷啟動 OOM 史）、有 HPA 的 `frontend`（同維度不得 HPA 與 VPA 並用）。
- **可考慮的候選**（先在 staging 累積建議值再評估）：`gotenberg`、`penalty-*-controller` 這類無狀態、requests 小、無 HPA 的服務；上 prod 前仍以 `Off` 看建議值，由 PR 改 manifest。

## 歷史載入後的對照（!39＋!43＋!45 之後）

- recommender 日誌出現 `Initializing VPA from history provider` 後接 `Adding pod with labels`，不再有 `Cannot get cluster history`：8 天歷史載入成功。
- 日誌另有大量 `Failed to add sample ... sample discarded (invalid or out of order)`（v=4 才看得到）：來自已不存在的 pod／容器的舊樣本，不影響現存 workload；未逐筆查證。
- gotenberg 的建議值載入前後相同：target 25m／128Mi，`uncappedTarget` 25m／100Mi，upper 500m／512Mi（即 `maxAllowed`）。它真的很閒，建議值落在 `pod-recommendation-min-*` 與 `minAllowed` 下限，不是被歷史改變。所以這個對照**不能**證明歷史對建議值有影響，只證明載入不再失敗。
- 要看歷史的實際效果，須挑一個有負載變化的 workload 在 staging 設 `Off` 的 VPA 比較。

## 未驗證
- 歷史對有負載變化的 workload 的建議值影響（見上）。
- `RestartContainer` 只測了拋棄式 pod，未對 gotenberg 實測。
