# 叢集容量設定

給調整節點規格或工作負載資源的人。每個叢集一份 `ClusterCapacityProfile`（`<cluster>.yaml`），是容量的唯一來源；ResourceQuota 由它推導，門禁驗算。

[← chepb-env-ai-deploy](../README.md)

```mermaid
---
config:
  look: neo
---
flowchart LR
    node["節點 allocatable"] --> profile["capacity/&lt;cluster&gt;.yaml"]
    profile --> gate["check-*-quota-headroom.py"]
    manifests["清單的 requests 與副本上限"] --> gate
    gate -->|"--write"| quota["ResourceQuota hard"]
    manifests --> pvc["check-prod-pvc-capacity.py"]
    profile --> pvc
```

## 欄位

| 欄位 | 意義 |
|------|------|
| `allocatable` | 節點實際可分配的 CPU 與記憶體（不是廠商規格） |
| `systemSlack` | 保留給系統的餘量 |
| `siblingSteady` | 同節點其他 namespace 的常態用量 |
| `embedding` | 嵌入推論的核心與執行緒預算 |
| `dataDisk.size` | 資料碟實體大小 |
| `dataDisk.declaredPvcCeiling` | PVC 宣告總量上限 |

欄位以各 profile 實際內容為準。

## 原則

| 資源 | 規則 |
|------|------|
| 記憶體 | `requests` 是排程依據；ResourceQuota 只限 `requests`，不設 `limits` |
| CPU | 同上，不設 `limits.cpu`，避免節流 |
| PVC | local-path 不強制容量，所有 PVC 與映像共用資料碟；上限只能在同一個 PR 提高並說明理由，用量下降時同步調低 |

不手改 ResourceQuota 或 live 的 PVC 大小。

## 節點擴充後同步

腳本讀取節點 allocatable，更新 profile 與配額：

```bash
scripts/ops/sync-node-capacity.sh <staging|prod> context <kubectl-context>
```

只能 SSH 進主機時：

```bash
scripts/ops/sync-node-capacity.sh <staging|prod> ssh <ssh-host>
```

## 手動調整

1. 查 allocatable：

   ```bash
   kubectl --context <kubectl-context> get node -o jsonpath='{.status.allocatable.cpu}{" "}{.status.allocatable.memory}{"\n"}'
   ```

2. 改 profile，或改工作負載的 requests。
3. 寫回配額並檢查：

   ```bash
   python3 ci/scripts/check-prod-quota-headroom.py --write
   ```

   ```bash
   python3 ci/scripts/check-staging-quota-headroom.py --write
   ```

   ```bash
   python3 ci/scripts/check-prod-pvc-capacity.py
   ```

4. 以 PR 合併。

離線模擬新容量時，用環境變數 `CHEPB_NODE_ALLOCATABLE_CPU`、`CHEPB_NODE_ALLOCATABLE_MEM` 覆寫 profile 值。
