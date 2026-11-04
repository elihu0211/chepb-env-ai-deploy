# ArgoCD 租戶架構與動態資源管理規範

本目錄維護叢集內 ArgoCD 核心應用程式、專案邊界（AppProjects）與租戶標準。

## 一、新專案租戶隔離標準（Tenant Isolation Baseline）

在單節點 k3s 平台上，為新專案建立 ArgoCD AppProject 時，必須遵循以下安全基線：

1. **嚴格禁止全域權限**：`spec.clusterResourceWhitelist: []` 必須留空，新專案不得擁有宣告 ClusterRole、StorageClass、CRD 或全域資源的權限。
2. **目的命名空間鎖定**：`spec.destinations` 僅能宣告該專案專屬命名空間（如 `<proj>-staging`）。
3. **安全標準（PSS）**：專屬命名空間必須標註 `pod-security.kubernetes.io/enforce: baseline`，禁止特權容器與 hostPath 掛載。
4. **網路邊界**：必須具備獨立 CiliumNetworkPolicy 宣告預設阻斷（Default-Deny），嚴禁跨專案橫向互連既有資料層（如 PostgreSQL/Valkey）。

## 二、硬體動態擴充與自動同步（Dynamic Capacity Auto-Sync）

當實體主機進行垂直擴展（如加裝 RAM 至 128GB、換大台 VM）時，禁止手動修改靜態常數。

請執行官方同步腳本，自動讀取即時 `node.status.allocatable` 並完成 GitOps 閉環推導：

```bash
# 測試區主機擴充：
scripts/ops/sync-node-capacity.sh staging ssh staging-server
# 或：
scripts/ops/sync-node-capacity.sh staging context <staging-context>

# 正式區主機（TWCC）擴充：
scripts/ops/sync-node-capacity.sh prod ssh <twcc-prod-host>
# 或：
scripts/ops/sync-node-capacity.sh prod context <prod-context>
```

門禁腳本 `check-staging-quota-headroom.py` 與 `check-prod-quota-headroom.py` 均支援環境變數 `CHEPB_NODE_ALLOCATABLE_MEM` 與 `CHEPB_NODE_ALLOCATABLE_CPU`，可在離線或 CI 模擬時注入新容量。
