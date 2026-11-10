---
type: how-to
applies-to: staging, prod
---

# 手動建立一次性 Job

適用於不經 Argo CD、也不是 CronJob 排程產生的 Job（backfill、驗證、診斷）。完成的 Job 與 pod 物件會一直釘住映像（單張 backend 映像 4.4～6GB）和 quota，所以生命週期要在建立時就交給 k8s 自己處理。理由與退役 `stale-job-reaper` 的條件見 [decisions.md](decisions.md) D15。

## 規則

| 建法 | Job | 配套 ConfigMap |
|------|-----|----------------|
| `kubectl create job --from=cronjob/X` 原樣使用 | 不加 `ttlSecondsAfterFinished`：owner 是該 CronJob，由它的 `successfulJobsHistoryLimit`／`failedJobsHistoryLimit` 治理（`check-cronjob-lifecycle-safety.py` 禁止兩者並存） | 無 |
| 沒有 owner（自寫 manifest，或 `--from` 之後摘掉 `ownerReferences`） | 必帶 `spec.ttlSecondsAfterFinished`（≤86400，隔天還能查 log）與 `spec.activeDeadlineSeconds`（≤604800） | `ownerReferences` 指向該 Job |

有 owner 的資源，Argo CD 不算孤兒，Job 被 TTL 回收時 k8s GC 連帶刪除。`activeDeadlineSeconds` 是卡在 Init 或拉不到映像時的安全網，不是調校值：取你預期時長的數倍，沒概念就用上限 604800，別把例行排程的短牆鐘上限複製過來（砍到進度正常的長跑，已經害過一次）。

## 沒有 owner 的 Job 加配套 ConfigMap

ConfigMap 要在 Job 之後建，因為 `ownerReferences` 需要 Job 的 uid。pod 在 ConfigMap 出現前停在 `ContainerCreating`，kubelet 會自動重試掛載，不會失敗。

```bash
kubectl -n "$NS" apply -f job.yaml          # job.yaml 內有 spec.ttlSecondsAfterFinished
JOB_UID=$(kubectl -n "$NS" get job "$JOB" -o jsonpath='{.metadata.uid}')
kubectl -n "$NS" create configmap "$JOB-code" --from-file=<檔案> --dry-run=client -o json \
  | jq --arg n "$JOB" --arg u "$JOB_UID" \
      '.metadata.ownerReferences = [{apiVersion: "batch/v1", kind: "Job", name: $n, uid: $u}]' \
  | kubectl -n "$NS" create -f -
```

已經做好這兩件事的腳本：

- `scripts/ops/run-golden-eval.sh`：摘掉 CronJob owner 後補 `activeDeadlineSeconds: 604800`，沿用範本的 TTL；`--overlay-file` 的 ConfigMap 掛 Job 為 owner。
- `scripts/ops/run-manual-penalty-sync.sh`：dry-run 產出後補 `ttlSecondsAfterFinished: 86400` 再 apply。
- `scripts/ops/job-force-sync-moj.yaml`：自帶 `ttlSecondsAfterFinished` 與 `activeDeadlineSeconds`。
- `scripts/ops/job-rename-kb-escaped-documents.yaml` 與 `run-rename-kb-escaped-documents.sh`：自帶 TTL 與上限；預設乾跑，`--apply` 要輸入 namespace 確認（[rename-kb-escaped-documents.md](rename-kb-escaped-documents.md)）。
