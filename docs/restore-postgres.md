---
type: how-to
applies-to: staging, prod
---

# 還原 Postgres 備份並驗證

給需要驗證或取回資料的維運者。需要 `kubectl`（可在該 namespace 建立 Cluster、NetworkPolicy、CiliumNetworkPolicy）與 `jq`。

[← 文件索引](README.md)

`chepb-postgres` 以 Barman Cloud plugin 做每日基礎備份與連續 WAL 歸檔（[D28](decisions.md)）。還原**不是原地**：從 S3 起一個暫時的 Cluster 再比對，線上資料庫不受影響。

```mermaid
---
config:
  look: neo
---
flowchart LR
    pg["chepb-postgres"] -->|"基礎備份＋WAL"| s3[("叢集內 SeaweedFS")]
    s3 -->|"recovery"| tmp["chepb-restore-test"]
    tmp --> cmp["與線上比對"] --> clean["清除暫時資源"]
```

## 備份設定

| 項目 | staging | prod |
|------|---------|------|
| 清單 | `infrastructure/overlays/staging/cnpg/` | `infrastructure/overlays/prod/` |
| bucket | `chepb-staging-pg-backups` | `chepb-pg-backups` |
| 排程與保留期 | 同目錄的 `scheduled-backup.yaml`、`objectstore.yaml` | 同左 |

staging 的 `langfuse-postgres`（`langfuse` namespace）用同一套做法：清單在 `apps/overlays/staging/langfuse/`，備份在 `langfuse` bucket 的 `pg-backups/` 前綴。
它沿用 Langfuse 應用的 S3 身分，所以應用端的金鑰也刪得掉備份。本頁步驟以 `chepb-postgres` 寫成，對它**未演練**；Langfuse 的 ClickHouse 沒有備份。

## 演練範圍

| 情境 | 狀態 |
|------|------|
| 還原最新備份並比對 | 兩區已演練 |
| 時間點還原 | prod 已演練 |
| 以還原結果頂替線上資料庫 | **未演練** |
| 主機整台損毀 | **無法復原**：備份與資料庫在同一台主機 |

## 前提

| 項目 | 判準 |
|------|------|
| 節點空間 | 容得下一份資料庫大小的 PVC；查 `kubectl get --raw /api/v1/nodes/<節點>/proxy/stats/summary` |
| PVC 大小 | 大於線上各資料庫大小總和（下方查詢），必要時調整步驟 2 的 `size` |
| 資源 | prod 與線上共用磁碟與 IO，維持步驟 2 的限制 |

設定目標環境（二擇一）：

```bash
CTX=envcite-staging NS=chepb-staging CNP_SRC=allow-cnpg-staging-apiserver
```

```bash
CTX=twcc-prod NS=chepb CNP_SRC=allow-cnpg-apiserver
```

```bash
k() { kubectl --context "$CTX" -n "$NS" "$@"; }
```

線上資料庫大小：

```bash
k exec chepb-postgres-1 -c postgres -- psql -U postgres -At -c \
  "select pg_size_pretty(sum(pg_database_size(datname))) from pg_database where not datistemplate"
```

## 步驟

### 1. 確認有可還原的備份

```bash
k get backups.postgresql.cnpg.io
k get cluster chepb-postgres -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
```

要有 `completed` 的備份，且 `ContinuousArchiving`、`LastBackupSucceeded` 為 `True`。

恢復窗口看 plugin 指標（`Cluster.status` 的備份時間欄位在 plugin 模式下不更新）：

```bash
k port-forward pod/chepb-postgres-1 19187:9187 >/dev/null & PF=$!; sleep 3
curl -s localhost:19187/metrics | grep -E '^barman_cloud_cloudnative_pg_io_(first_recoverability_point|last_available_backup_timestamp)'
kill $PF
```

兩個值為 unix 秒：最早可還原時間、最近一次成功備份。

### 2. 建立暫時的 Cluster

```bash
IMG=$(k get cluster chepb-postgres -o jsonpath='{.status.image}')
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

| 欄位 | 理由 |
|------|------|
| `imageName` 取 `status.image` | 線上經 ImageCatalog 解析映像，`spec` 沒有映像字串 |
| `storageClass: chepb-standard` | 回收策略為 `Delete`；`chepb-ssd` 是 `Retain`，會留下資料 |
| `seaweedfs-access` 標籤 | 通過 SeaweedFS 的入口政策 |
| `barmanObjectName`、`serverName` | 必須與線上的 `ObjectStore` 與備份目錄一致 |

### 3. 補臨時網路政策

namespace 預設拒絕連線，暫時 Cluster 需要連到 operator 與 kube-apiserver。**不要放進 git。**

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

k get cnp "$CNP_SRC" -o json \
  | jq --arg ns "$NS" '.metadata={name:"drill-restore-test-apiserver",namespace:$ns,labels:{drill:"restore-test"}}
      | .spec.endpointSelector={matchLabels:{"cnpg.io/cluster":"chepb-restore-test"}} | del(.status)' \
  | k apply -f -
```

DNS 與 SeaweedFS 連線沿用既有的 `allow-dns`、`allow-seaweedfs-access-egress`、`allow-seaweedfs-ingress`。改過網路政策時，先以 `k get netpol,cnp` 對照。

### 4. 等 Cluster 回到 healthy

```bash
k get cluster chepb-restore-test -w
```

階段依序為 `Setting up primary`、`Primary instance is being restarted`、`Cluster in healthy state`。長時間停在第一階段時看還原 Job 的日誌與事件，最常見是網路政策沒補到。

### 5. 比對資料

```bash
for p in chepb-postgres-1 chepb-restore-test-1; do
  echo "== $p =="
  k exec $p -c postgres -- psql -U postgres -d app -At -F ' ' -c \
    "select 'ref.admin_door_plates', count(*) from ref.admin_door_plates"
  k exec $p -c postgres -- psql -U postgres -d keycloak -At -F ' ' -c \
    "select 'keycloak.user_entity', count(*) from user_entity union all select 'keycloak.client', count(*) from client union all select 'keycloak.credential(otp)', count(*) from credential where type='otp'"
  k exec $p -c postgres -- psql -U postgres -d keycloak -At -c \
    "select 'keycloak.credential md5', md5(string_agg(id||user_id||type||coalesce(secret_data,'')||coalesce(credential_data,''), ',' order by id)) from credential"
  k exec $p -c postgres -- psql -U postgres -At -c \
    "select datname, pg_size_pretty(pg_database_size(datname)) from pg_database where not datistemplate order by 1"
done
```

| 比對項 | 通過判準 |
|--------|----------|
| 各資料庫大小 | 相近 |
| 變動慢的表筆數 | 相同 |
| `keycloak.credential` 的 md5 | 相同：密碼與 TOTP 密鑰原樣還原 |
| 持續寫入的表 | 備份後的新增列不在還原結果，可略少 |

### 6. 清理

```bash
k delete cluster.postgresql.cnpg.io chepb-restore-test
k delete networkpolicy drill-restore-test
k delete ciliumnetworkpolicy drill-restore-test-apiserver
k get pods,pvc,netpol,cnp -l drill=restore-test
kubectl --context "$CTX" get pv | grep restore-test || echo "pv 已清"
```

最後兩個查詢應為空（pod 與 PVC 需稍候）。

## 時間點還原

步驟 2 的 `bootstrap.recovery` 加上 `recoveryTarget`：

```yaml
  bootstrap:
    recovery:
      source: origin
      recoveryTarget:
        targetTime: "<RFC 3339，含時區，例 2030-01-01T04:00:00Z>"
```

| 規則 | 說明 |
|------|------|
| 時間範圍 | 在保留期內，且晚於最早的基礎備份完成時間 |
| 時區 | 未寫時區視為 UTC |
| 驗證方式 | 比對一項「目標時間之後才改變」的資料（如 Keycloak 的 `migration_model.version`），不能只比筆數 |
| 代價 | 目標時間之後寫入的資料不存在 |

## 取回資料到線上

| 做法 | 狀態與注意事項 |
|------|----------------|
| 從暫時 Cluster `pg_dump` 需要的資料，匯回線上 | 建議路徑 |
| 以暫時 Cluster 頂替 `chepb-postgres` | 未演練；`chepb-ssd` 的舊 PV 不會自動刪除、pooler 與服務連線指向原名稱、Argo CD selfHeal 會還原手動修改 |

Keycloak 的 realm 與使用者只在 `keycloak` 資料庫；升版前先確認有新備份。
