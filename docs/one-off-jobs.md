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
    q -->|"有：--from=cronjob 建立（可換指令）"| a["不加 TTL<br/>由 history limit 回收"]
    q -->|"沒有：自寫或摘掉 owner"| b["帶 TTL 與 activeDeadlineSeconds"]
    b --> c{"需要配套 ConfigMap？"}
    c -->|"是"| d["ownerReferences 指向該 Job"]
```

| 欄位（無 owner 時） | 上限 | 用意 |
|---------------------|------|------|
| `spec.ttlSecondsAfterFinished` | 86400 | 隔天仍能查 log |
| `spec.activeDeadlineSeconds` | 604800 | 卡在 Init 或拉不到映像時的安全網；取預期時長的數倍 |

`activeDeadlineSeconds` 不是調校值：不要沿用排程任務的短上限，否則會中斷正常的長時間作業。

## 只跑其中一個指令

多階段的 CronJob 只要重跑一段，或同一支要換參數時，由它建 Job 再換掉指令。映像、連線、資源與環境變數沿用該區現在的設定，不另寫一份 Job 清單；owner 仍是該 CronJob，不必加 TTL。

```bash
CTX=envcite-staging NS=chepb-staging
FROM=chepb-legal-ontology-pipeline JOB=rerun-interpretations
CMD='["python","-m","chepb.cli.sync_moenv_interpretations"]'
kubectl --context "$CTX" -n "$NS" create job "$JOB" --from="cronjob/$FROM" --dry-run=client -o json \
  | jq --argjson cmd "$CMD" '.spec.template.spec.containers[0].command = $cmd' \
  | kubectl --context "$CTX" -n "$NS" create -f -
```

| 要重跑的 | `FROM` | `CMD` 的模組與參數 |
|----------|--------|--------------------|
| 全國法規與罰則 | `chepb-legal-ontology-pipeline` | `chepb.cli.sync_moj_laws --penalty-time-budget-seconds 3600` |
| 環境部函釋 | 同上 | `chepb.cli.sync_moenv_interpretations` |
| 罰鍰附表 | 同上 | `chepb.cli.sync_penalty_amount_tables` |
| 罰鍰金額對帳 | 同上 | `chepb.cli.reconcile_penalty_amounts --yes`（先用 `--dry-run` 看會改哪些列） |
| 重抽落後版本的裁罰特徵 | `chepb-sync-moenv-penalty-cases` | `chepb.cli.sync_moenv_penalty_cases --enrich-only --re-enrich` |

法規流水線其餘階段在應用倉 `chepb.cli.cron_runner` 的 `legal-ontology-pipeline`。每一段都能重跑；重抽裁罰特徵中斷後再建一次就會接續。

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
| `run-manual-kg-extraction.sh` | 由 CronJob 建立 | 第一個參數選環境（必填） |
| `run-manual-interpretation-skos-reprocess.sh` | 由 CronJob 建立 | 參數選環境（預設 staging） |
| `run-force-sync-moj.sh` | 由 `chepb-legal-ontology-pipeline` 建立，換掉指令 | 第一個參數選環境（必填） |

各腳本參數見檔頭。`current-context` 是共用狀態，腳本一律帶 `--context`：以參數選環境的腳本由環境推得（prod＝`twcc-prod`、staging＝`envcite-staging`），本機名稱不同時以 `KUBE_CONTEXT` 覆寫。手打的 `kubectl` 也要指定 `--context`。
