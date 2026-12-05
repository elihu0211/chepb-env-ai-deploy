---
type: how-to
applies-to: staging
---

# 還原 Postgres 備份並驗證

staging 的 `chepb-postgres` 用 Barman Cloud plugin 做每日基礎備份加連續 WAL 歸檔（[decisions.md](decisions.md) D28）。**沒還原過的備份不算備份**：本文是 2026-12-05 在 staging 實際演練過的步驟，還原到一個暫時的 Cluster、比對資料、再清掉。prod 還沒有備份（啟用後 `applies-to` 補上 prod，網路政策那一步要先對照 prod 的 overlay，見下）。

還原**不是原地**：plugin 從 S3 起一個全新的 Cluster，套用基礎備份再重放 WAL。所以演練不影響線上的 `chepb-postgres`；也因此真正要頂替線上資料庫時，要另外處理改名、PVC 與連線，見[不在本文範圍](#不在本文範圍)。

## 前提

- 備份在叢集內的 SeaweedFS（bucket `chepb-staging-pg-backups`，目錄 `chepb-postgres/`），與資料庫同一台主機：主機或磁碟整台壞掉時，備份跟著沒了。
- `kubectl` 能連到 staging，對 `chepb-staging` 有建立 Cluster、NetworkPolicy、CiliumNetworkPolicy 的權限。context 名稱以你的設定為準，下面用 `envcite-staging`。
- 節點要有空間：暫時 Cluster 的 PVC 約等於資料庫大小（`app` 約 8 GB；用 15Gi）。

```bash
CTX=envcite-staging NS=chepb-staging
k() { kubectl --context "$CTX" -n "$NS" "$@"; }
```

## 步驟

### 1. 確認有可還原的備份

```bash
k get backups.postgresql.cnpg.io   # 要有 PHASE=completed 的項目
k get cluster chepb-postgres -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
```

`ContinuousArchiving` 與 `LastBackupSucceeded` 都要是 `True`。看恢復窗口與最近備份時間用 plugin 的指標，不要用 `Cluster.status.firstRecoverabilityPoint`／`lastSuccessfulBackup`：plugin 模式下這兩個欄位不更新（停在 2026-11 最後一次內建備份）：

```bash
k port-forward pod/chepb-postgres-1 19187:9187 >/dev/null & PF=$!; sleep 3
curl -s localhost:19187/metrics | grep -E '^barman_cloud_cloudnative_pg_io_(first_recoverability_point|last_available_backup_timestamp)'
kill $PF
```

兩個值是 unix 秒（`date -u -r <值>` 轉成時間）：第一個是可還原的最早時間點，第二個是最近一次成功備份的完成時間。

### 2. 建立暫時的還原 Cluster

映像與線上相同，儲存用 `chepb-standard`（reclaim 是 `Delete`）：`chepb-ssd` 是 `Retain`，刪掉 Cluster 後 PV 與資料會留在節點上。`seaweedfs-access` 標籤讓 pod 通過 SeaweedFS 的 NetworkPolicy。

```bash
IMG=$(k get cluster chepb-postgres -o jsonpath='{.spec.imageName}')
k apply -f - <<YAML
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: chepb-restore-test
  labels: {drill: restore-test}
spec:
  instances: 1
  imageName: ${IMG}
  inheritedMetadata:
    labels: {seaweedfs-access: "true", drill: restore-test}
  storage: {size: 15Gi, storageClass: chepb-standard}
  resources:
    requests: {cpu: "1", memory: 2Gi}
    limits: {cpu: "1", memory: 2Gi}
  bootstrap:
    recovery:
      source: origin
  externalClusters:
    - name: origin
      plugin:
        name: barman-cloud.cloudnative-pg.io
        parameters:
          barmanObjectName: chepb-postgres-backups
          serverName: chepb-postgres
YAML
```

`barmanObjectName` 是 `ObjectStore` 的名稱，`serverName` 是 bucket 內的備份目錄（對應線上 Cluster 的 `spec.plugins[].parameters.serverName`），兩者必須與線上一致，否則找不到備份。

### 3. 補臨時網路政策

`chepb-staging` 有 `default-deny-all`，新 Cluster 的 pod 連不到 operator 與 kube-apiserver，還原 Job 會卡住。這兩個資源只為演練存在，步驟 6 刪除；**不要放進 GitOps**。

```bash
k apply -f - <<YAML
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: drill-restore-test
  labels: {drill: restore-test}
spec:
  podSelector: {matchLabels: {cnpg.io/cluster: chepb-restore-test}}
  policyTypes: [Ingress, Egress]
  ingress:
    - from: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: cnpg-system}}}]
      ports: [{port: 8000, protocol: TCP}]
    - from: [{podSelector: {matchLabels: {cnpg.io/cluster: chepb-restore-test}}}]
  egress:
    - to: [{podSelector: {matchLabels: {cnpg.io/cluster: chepb-restore-test}}}]
    - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: cnpg-system}}}]
YAML

k get cnp allow-cnpg-staging-apiserver -o json \
  | jq --arg ns "$NS" '.metadata={name:"drill-restore-test-apiserver",namespace:$ns,labels:{drill:"restore-test"}}
      | .spec.endpointSelector={matchLabels:{"cnpg.io/cluster":"chepb-restore-test"}} | del(.status)' \
  | k apply -f -
```

DNS 與 SeaweedFS 出口由既有的 `allow-dns`、`allow-seaweedfs-access-egress` 涵蓋。這一步是 staging 的網路政策；prod 的 overlay 檔案不同（`allow-cnpg-egress.yaml` 等），在 prod 演練前先 `kubectl get netpol,cnp` 對照再改。

### 4. 等 Cluster 回到 healthy

```bash
k get cluster chepb-restore-test -w   # 約 3 分鐘（staging 約 8 GB）
```

階段依序是 `Setting up primary`（還原 Job）、`Primary instance is being restarted`、`Cluster in healthy state`。卡在 `Setting up primary` 超過幾分鐘，看還原 Job 的 pod 日誌與事件，最常見是網路政策沒補到。

### 5. 比對資料

線上資料持續在寫，所以挑變動慢的表比精確筆數，加上資料庫大小：

```bash
for p in chepb-postgres-1 chepb-restore-test-1; do
  echo "== $p =="
  k exec $p -c postgres -- psql -U postgres -d app -At -F ' ' -c \
    "select 'ref.admin_door_plates', count(*) from ref.admin_door_plates"
  k exec $p -c postgres -- psql -U postgres -d keycloak -At -F ' ' -c \
    "select 'keycloak.user_entity', count(*) from user_entity union all select 'keycloak.client', count(*) from client"
  k exec $p -c postgres -- psql -U postgres -At -c \
    "select datname, pg_size_pretty(pg_database_size(datname)) from pg_database where not datistemplate order by 1"
done
```

2026-12-05 的結果：兩邊 `app`（7880 MB）、`keycloak`（15 MB）、`litellm` 大小相同，`ref.admin_door_plates` 427,562、`keycloak.user_entity` 17、`keycloak.client` 17 完全一致。`reg.penalty_cases` 這類持續寫入的表，備份之後的新增列不會在還原結果裡，筆數可能略少，不代表壞掉。

### 6. 清理

```bash
k delete cluster.postgresql.cnpg.io chepb-restore-test
k delete networkpolicy drill-restore-test
k delete ciliumnetworkpolicy drill-restore-test-apiserver
k get pods,pvc,netpol,cnp -l drill=restore-test            # 應為空（pod 與 PVC 要等約 1 分鐘）
kubectl --context "$CTX" get pv | grep restore-test || echo "pv 已清"
```

## 時間點還原

在 `bootstrap.recovery` 加 `recoveryTarget.targetTime`，其餘同步驟 2：

```yaml
  bootstrap:
    recovery:
      source: origin
      recoveryTarget:
        targetTime: "2026-12-05T04:00:00Z"   # 要寫時區；沒寫時區會被當成 UTC
```

目標時間必須落在恢復窗口（保留 7 天）內，且晚於最早的基礎備份完成時間。這個寫法來自 plugin 官方文件，**本庫還沒演練過**。

## 不在本文範圍

- **用還原出的資料頂替線上的 `chepb-postgres`**：還沒演練。要先處理的事：`chepb-ssd` 是 `Retain`，舊 PVC 與 PV 不會隨 Cluster 刪除；poolers 與各服務的連線指向 `chepb-postgres` 這個名字；Argo CD 的 selfHeal 會把手動改的 Cluster 改回 Git 的版本。能只還原單一資料庫時，較安全的路徑是從還原出的暫時 Cluster `pg_dump` 出需要的資料，再匯回線上。
- **主機整台損毀**：備份在同一台主機，這份手冊救不了。要擋需要主機外的 S3 相容儲存（D28 取捨）。
- **Keycloak**：它的 realm 與使用者只存在 `keycloak` 資料庫，升版前先確認有新的備份，或先 `pg_dump` 一份。
