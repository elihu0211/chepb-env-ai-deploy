---
type: how-to
applies-to: staging, prod
---

# 手動建立一次性 Job

給執行 backfill、驗證、診斷的維運者：適用於不經 Argo CD、也不是排程產生的 Job。完成的 Job 與 pod 會持續佔用映像與 quota，生命週期要在建立時就交給 Kubernetes（[D15](decisions.md)）。

[← 文件索引](README.md)

## 判斷規則

```mermaid
---
config:
  look: neo
---
flowchart TD
    q{"Job 有 CronJob owner？"}
    q -->|"有：--from=cronjob 原樣建立"| a["不加 TTL<br/>由 history limit 回收"]
    q -->|"沒有：自寫或摘掉 owner"| b["帶 TTL 與 activeDeadlineSeconds"]
    b --> c{"需要配套 ConfigMap？"}
    c -->|"是"| d["ownerReferences 指向該 Job"]
```

| 欄位（無 owner 時） | 上限 | 用意 |
|---------------------|------|------|
| `spec.ttlSecondsAfterFinished` | 86400 | 隔天仍能查 log |
| `spec.activeDeadlineSeconds` | 604800 | 卡在 Init 或拉不到映像時的安全網；取預期時長的數倍 |

`activeDeadlineSeconds` 不是調校值：不要沿用排程任務的短上限，否則會中斷正常的長時間作業。

## 配套 ConfigMap

`ownerReferences` 需要 Job 的 uid，所以 ConfigMap 在 Job 之後建；pod 會停在 `ContainerCreating` 直到掛載成功。

```bash
kubectl -n "$NS" apply -f job.yaml
JOB_UID=$(kubectl -n "$NS" get job "$JOB" -o jsonpath='{.metadata.uid}')
kubectl -n "$NS" create configmap "$JOB-code" --from-file=<檔案> --dry-run=client -o json \
  | jq --arg n "$JOB" --arg u "$JOB_UID" \
      '.metadata.ownerReferences = [{apiVersion: "batch/v1", kind: "Job", name: $n, uid: $u}]' \
  | kubectl -n "$NS" create -f -
```

## 現成腳本

| 腳本（`scripts/ops/`） | 建法 | 指定叢集 |
|------------------------|------|----------|
| `run-golden-eval.sh` | 由 CronJob 範本建立後摘掉 owner，補上限；ConfigMap 掛 Job | 環境變數 `KUBE_CONTEXT`、`NAMESPACE`，預設 staging |
| `run-manual-penalty-sync.sh` | 由 CronJob 建立，另加 TTL | 第一個參數（必填） |
| `run-manual-kg-extraction.sh` | 由 CronJob 建立 | 只能選環境（**預設 prod**）；叢集取 `current-context` |
| `run-manual-interpretation-skos-reprocess.sh` | 由 CronJob 建立 | 只能選環境（預設 staging）；叢集取 `current-context` |
| `run-force-sync-moj.sh` | 用 `job-force-sync-moj.yaml`，自帶 TTL 與上限 | 只能選環境（必填）；叢集取 `current-context` |

各腳本參數見檔頭。`current-context` 是共用狀態，其他終端機會改到它。取 `current-context` 的腳本，用只含目標叢集的暫時 kubeconfig 執行（以 KG 抽取為例）：

```bash
kubectl config view --minify --flatten --context <context> > ./ops.kubeconfig
```

```bash
KUBECONFIG=./ops.kubeconfig bash scripts/ops/run-manual-kg-extraction.sh <prod|staging>
```

```bash
rm -f ./ops.kubeconfig
```
