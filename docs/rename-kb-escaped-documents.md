---
type: how-to
applies-to: staging, prod
---

# 還原知識庫文件的逸出檔名

給修正知識庫資料的維運者。`kb.documents.name` 若是 `_E4_B8_83` 形式（UTF-8 位元組寫成 `_XX`），解析後的 `kb.chunks.context_header` 也帶同樣名稱。需要可在目標 namespace 建立 Job 與 exec 進 Postgres 的 `kubectl`。

[← 文件索引](README.md)

Job 不在任何 kustomization，只由人執行（[one-off-jobs.md](one-off-jobs.md)）。

```mermaid
---
config:
  look: neo
---
flowchart LR
    a["前置 SELECT"] --> b["乾跑"] --> c{"報告符合預期？"}
    c -->|"否"| stop["停止，交人判斷"]
    c -->|"是"| d["--apply"] --> e["改名、排入重新解析"] --> f["解析完成後驗證"]
```

## 前提

| 項目 | 判準 |
|------|------|
| 映像 | 該區 backend 含 `chepb.cli.rename_kb_escaped_documents`；缺少時以 `No module named` 失敗、不寫入 |
| 執行端 | 互動終端機（`--apply` 要輸入 namespace 名稱） |
| context | prod 為 `twcc-prod`；staging 以 `KUBE_CONTEXT=envcite-staging` 指定（腳本預設值是 `default`） |

## 步驟

### 1. 前置 SELECT（唯讀）

```bash
CTX=envcite-staging NS=chepb-staging
```

prod 改用 `CTX=twcc-prod NS=chepb`。

```bash
PG=$(kubectl --context "$CTX" -n "$NS" get pod -l cnpg.io/cluster=chepb-postgres,cnpg.io/instanceRole=primary -o name)
psql_in() { kubectl --context "$CTX" -n "$NS" exec -i "$PG" -c postgres -- psql -d app -v ON_ERROR_STOP=1; }
psql_in <<'SQL'
SELECT dataset_name, count(*) AS docs
FROM kb.documents WHERE name ~ '(_[0-9A-F]{2}){2,}' GROUP BY 1 ORDER BY 1;

SELECT doc_id, status, generation, name
FROM kb.documents WHERE name ~ '(_[0-9A-F]{2}){2,}' ORDER BY dataset_name, name;

SELECT count(*) AS chunks, count(DISTINCT doc_id) AS docs
FROM kb.chunks WHERE context_header ~ '(_[0-9A-F]{2}){2,}';
SQL
```

記下三組數字供後續對照。

### 2. 乾跑

```bash
KUBE_CONTEXT=envcite-staging scripts/ops/run-rename-kb-escaped-documents.sh staging
```

| 參數 | 作用 |
|------|------|
| `prod`／`staging` | 目標環境 |
| `--dataset <名稱>` | 指定知識庫，可重複；預設值見腳本檔頭 |
| `--image <tag 或完整映像>` | 覆寫映像；預設取該區目前使用的 backend |
| `--apply` | 寫入；省略即乾跑 |

| `items[].action` | 意義 | 處置 |
|------------------|------|------|
| `rename_and_reparse` | 將改名並重新解析 | `--apply` 處理 |
| `skip_in_flight` | 仍在 `queued`／`parsing`／`deferred` | 解析完再跑 |
| `skip_name_collision` | 還原後撞名 | 由人決定，不覆蓋 |

通過判準：`counts.candidates` 與步驟 1 相符、`name_after` 可讀、沒有非預期的 `skip_*`。

### 3. 寫入

```bash
KUBE_CONTEXT=envcite-staging scripts/ops/run-rename-kb-escaped-documents.sh staging --apply
```

每份文件一個交易；失敗的標 `failed`、Job 非零結束。寫入冪等，查明後可重跑。

### 4. 立即驗證

```bash
psql_in <<'SQL'
SELECT dataset_name, count(*) FROM kb.documents WHERE name ~ '(_[0-9A-F]{2}){2,}' GROUP BY 1;
SELECT dataset_name, status, count(*) FROM kb.documents GROUP BY 1, 2 ORDER BY 1, 2;
SQL
```

第一個查詢只剩被跳過的文件；第二個查詢觀察 `queued → parsing → succeeded`。

### 5. 重新解析完成後驗證

```bash
psql_in <<'SQL'
SELECT count(*) AS escaped_documents
FROM kb.documents WHERE name ~ '(_[0-9A-F]{2}){2,}';
SELECT count(*) AS chunks_with_escaped_header
FROM kb.chunks WHERE context_header ~ '(_[0-9A-F]{2}){2,}';
SELECT DISTINCT d.doc_id, d.status, d.generation, d.name
FROM kb.chunks c JOIN kb.documents d USING (doc_id)
WHERE c.context_header ~ '(_[0-9A-F]{2}){2,}';
SQL
```

兩個計數應為 0；否則第三個查詢列出未被處理的文件。

## Job 規格

清單 [`job-rename-kb-escaped-documents.yaml`](../scripts/ops/job-rename-kb-escaped-documents.yaml) 含佔位符，由腳本代換。

| 項目 | 理由 |
|------|------|
| 每次新名稱，區分 dry／apply | log 各自可查 |
| TTL、`activeDeadlineSeconds` | 無 owner 的 Job 必備 |
| `backoffLimit: 0` | 失敗由人看過報告再重跑 |
| `postgres-access` 標籤 | 只需要連 Postgres |

歷史對話狀態（`public.checkpoint_*`）中的舊名稱屬歷史紀錄，不處理。
