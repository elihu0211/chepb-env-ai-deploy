---
type: how-to
applies-to: staging, prod
---

# 還原 kb.documents 的逸出檔名

`kb.documents.name` 有 `_E4_B8_83` 形式的逸出名稱（UTF-8 位元組被寫成 `_XX`），文件解析時又把名稱固化進 `kb.chunks.context_header`。程式碼庫的 `python -m chepb.cli.rename_kb_escaped_documents` 處理這批存量：每份文件在同一個交易內把名稱改回原文、重算 `name_bigrams`、狀態改 `queued` 並以 backfill 優先序排入重新解析；解析 worker 重切後 `context_header` 與嵌入跟著重算。新上傳的檔案在入口就會還原，這裡只處理已經在庫裡的。

資料修正的時機由人決定，所以這個 Job **不經 Argo CD、不在任何 kustomization 裡**，只在 `scripts/ops/` 由人手動執行。生命週期規則見 [one-off-jobs.md](one-off-jobs.md)。

## 前提

- 該區跑的 backend 映像含這支 CLI（程式碼庫 MR !4892 已合併、映像已建好、該區已上線）。prod 的映像由 `promote-prod` 晉升，晉升前 prod 跑的映像沒有這支 CLI，乾跑會以 `No module named` 失敗，不會寫入。
- `kubectl` 能連到目標叢集（prod 的 context 是 `twcc-prod`，staging 是 `default`），對該 namespace 有建立 Job 的權限。
- 執行端不是 CI、不是 Argo CD：`--apply` 要在互動終端機輸入 namespace 名稱確認，腳本沒辦法被自動流程執行。

## 步驟

### 1. 查詢連線與前置 SELECT

唯讀。下面的 `psql_in` 之後都重複使用；prod 換成 `CTX=twcc-prod NS=chepb`。

```bash
CTX=default NS=chepb-staging
PG=$(kubectl --context "$CTX" -n "$NS" get pod -l cnpg.io/cluster=chepb-postgres,cnpg.io/instanceRole=primary -o name)
psql_in() { kubectl --context "$CTX" -n "$NS" exec -i "$PG" -c postgres -- psql -d app -v ON_ERROR_STOP=1; }
```

```bash
psql_in <<'SQL'
-- 逸出名稱的文件，依知識庫
SELECT dataset_name, count(*) AS docs
FROM kb.documents WHERE name ~ '(_[0-9A-F]{2}){2,}' GROUP BY 1 ORDER BY 1;

-- 候選明細：只有 succeeded／failed 這類已落地的狀態會被改；queued／parsing／deferred 會被跳過
SELECT doc_id, status, generation, name
FROM kb.documents WHERE name ~ '(_[0-9A-F]{2}){2,}' ORDER BY dataset_name, name;

-- 名稱固化進切塊前置標題的範圍
SELECT count(*) AS chunks, count(DISTINCT doc_id) AS docs
FROM kb.chunks WHERE context_header ~ '(_[0-9A-F]{2}){2,}';
SQL
```

記下這三組數字，後面逐項對照。2026-11-10 以正式區 SELECT 結果離線乾跑的樣本：掃 970 份、8 份候選、無撞名。

### 2. 乾跑

```bash
scripts/ops/run-rename-kb-escaped-documents.sh staging                 # 或 prod
scripts/ops/run-rename-kb-escaped-documents.sh prod --dataset chepb-kb-waste   # 指定知識庫（可重複）
```

不帶 `--apply` 時 Job 以 `--dry-run` 執行，只印 JSON 報告，不寫任何東西。腳本結束時會把 log 印出來，Loki 也收得到。映像預設取目標 namespace 裡 CronJob `chepb-enqueue-kb-reparse` 現在的映像（該區工作負載正在跑的那張）；要指定就加 `--image <tag|完整映像>`。

報告 `items[].action` 的意義：

| action | 意義 | 處置 |
|--------|------|------|
| `rename_and_reparse` | 會改名並排入重新解析 | `--apply` 時處理 |
| `skip_in_flight` | 文件還在 `queued`／`parsing`／`deferred` | 等它解析完再跑一次 |
| `skip_name_collision` | 還原後的名稱在同一知識庫已有另一份文件（或本批較早的一份先佔用） | 不覆蓋也不合併，交人決定 |

對照步驟 1 的候選明細：`counts.candidates` 與逸出名稱的文件數相符，`name_after` 都是讀得懂的原文，沒有非預期的 `skip_*`。

### 3. 寫入

```bash
scripts/ops/run-rename-kb-escaped-documents.sh staging --apply
```

腳本先印出 context、namespace、映像與參數，要求輸入 namespace 名稱才會建立 Job。每份文件各一個交易，所以中途失敗不會留下半改的文件：成功的已經改名並入列，失敗的在報告裡標 `failed`（Job 以非零結束）。寫入是冪等的，改過的名稱已不是逸出形式，看過 log 後重跑只會處理剩下的。

### 4. 寫入之後立刻驗證

```bash
psql_in <<'SQL'
-- 應為 0 列：名稱已全部改回（被跳過的文件除外，它們仍會出現）
SELECT dataset_name, count(*) FROM kb.documents WHERE name ~ '(_[0-9A-F]{2}){2,}' GROUP BY 1;

-- 重新解析進度：這批文件會經過 queued → parsing → succeeded
SELECT status, count(*) FROM kb.documents WHERE dataset_name = 'chepb-kb-waste' GROUP BY 1 ORDER BY 1;
SQL
```

### 5. 重新解析完成之後再驗證

等這批文件都回到 `succeeded`（沒有 `queued`／`parsing`／`deferred`），`context_header` 才會換成新名稱：

```bash
psql_in <<'SQL'
-- 兩個都應為 0
SELECT count(*) AS escaped_documents
FROM kb.documents WHERE name ~ '(_[0-9A-F]{2}){2,}';
SELECT count(*) AS chunks_with_escaped_header
FROM kb.chunks WHERE context_header ~ '(_[0-9A-F]{2}){2,}';
SQL
```

文件都已 `succeeded` 而 `chunks_with_escaped_header` 仍不是 0，代表有文件沒被選中（被 `skip_*` 跳過）或重新解析沒換掉標題，先查：

```sql
SELECT DISTINCT d.doc_id, d.status, d.generation, d.name
FROM kb.chunks c JOIN kb.documents d USING (doc_id)
WHERE c.context_header ~ '(_[0-9A-F]{2}){2,}';
```

## Job 規格

| 項目 | 值 | 理由 |
|------|----|------|
| 清單 | `scripts/ops/job-rename-kb-escaped-documents.yaml` | 佔位符由腳本代換；原樣 apply 會被 API 拒絕 |
| 名稱 | `chepb-rename-kb-escaped-documents-<時間>-<dry\|apply>` | 每次執行一個新名稱，乾跑與寫入的 log 各自可查 |
| `ttlSecondsAfterFinished` | 86400 | 無 owner 的 Job 必帶；隔天還能查 log |
| `activeDeadlineSeconds` | 3600 | 卡在拉映像的安全網，不是調校值 |
| `backoffLimit` | 0 | 失敗不自動重試，由人讀過報告再重跑 |
| pod label | `postgres-access: "true"` | 只連 Postgres；改名不編碼，不需要 embedding／valkey 出口 |
| 資料庫 | `chepb-postgres:5432`（pooler） | 與同一個 bootstrap 的 `enqueue-kb-reparse` 相同 |

## 不在範圍內

`public.checkpoint_blobs`／`public.checkpoint_writes` 裡的歷史對話狀態含舊名稱，屬於歷史紀錄，這支 CLI 不動它。
