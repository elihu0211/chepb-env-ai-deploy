# ArgoCD 租戶架構與動態資源管理規範

本目錄維護叢集內 ArgoCD 核心應用程式、專案邊界（AppProjects）與租戶標準。

## 一、AppProject 權限邊界（Tenant Isolation Baseline）

在單節點 k3s 平台上，為租戶建立 ArgoCD AppProject 時，遵循最小權限原則——範圍跟著實際職責走，不是無條件清空：

1. **`spec.clusterResourceWhitelist`：逐項列名，每項都要能回答「哪個 Application 用它、為什麼」**。不是必須留空——`appproject-chepb.yaml` 的 StorageClass／Namespace／PriorityClass 都是 chepb 自己工作負載的實際職責所需，逐項列名並附註解說明用途；新增項目前先確認真的需要，不要整組放行。
2. **`spec.destinations`：列出租戶實際使用的所有 namespace，逐項列名**。不限於租戶自己的 `<proj>`／`<proj>-staging`——`appproject-chepb.yaml` 另外還有 `nginx-gateway`（自帶 Gateway 資源）、`langfuse`／`langfuse-prod`（自管的 LLM observability）、`monitoring`（自帶的告警規則）等有明確理由的跨 namespace 項目，同樣逐項附理由，不是整個叢集放行。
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
