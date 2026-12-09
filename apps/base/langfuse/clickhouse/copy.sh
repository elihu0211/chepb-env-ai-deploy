#!/bin/bash
# 把 chart 內建 ClickHouse（SRC_HOST）的 default 資料庫複製到自管 ClickHouse（DST_HOST）。
#
# 可重複執行：Replacing／Aggregating 引擎的表直接重複 INSERT（同一個排序鍵合併後只剩一筆，
# 結果不變）；其他引擎（event_log 是 MergeTree，排序鍵不唯一）只補目標還沒有的 id；
# 沒有 id 欄的表只在目標為空時複製。
# 新舊伺服器的連線密碼相同（LANGFUSE_CLICKHOUSE_PASSWORD，由環境變數 CLICKHOUSE_PASSWORD 帶入）。
#
# 有 TTL 的表只處理還沒過期的列：舊版（25.2）只在背景 merge 清過期列，兩次 merge 之間來源一直留著一批；
# 新版（26.x）的 INSERT 會立刻套 TTL，過期列根本寫不進目標。照單全收地比對，來源永遠多出那一批，
# 嚴格驗證就會失敗，與資料有沒有遺失無關。TTL 運算式從目標的表定義取，不寫死保留天數。
#
# 環境變數：SRC_HOST、DST_HOST、STRICT（true 時驗證不過就失敗；來源仍有寫入時別開）、
# WAIT_SECONDS（兩邊都連上之後先等這麼久，讓舊的寫入者結束）、
# SKIP_IF_SOURCE_ABSENT（true 且來源的 DNS 已不存在＝舊儲存已被移除，直接成功結束；
# 只看 DNS，連得上卻回錯誤、或解析得到卻連不上，一律照常失敗）。
set -euo pipefail

SRC_HOST="${SRC_HOST:-langfuse-clickhouse}"
DST_HOST="${DST_HOST:-langfuse-ch}"
STRICT="${STRICT:-false}"
WAIT_SECONDS="${WAIT_SECONDS:-0}"
SKIP_IF_SOURCE_ABSENT="${SKIP_IF_SOURCE_ABSENT:-false}"

if [ "${SKIP_IF_SOURCE_ABSENT}" = "true" ] && ! getent hosts "${SRC_HOST}" >/dev/null; then
  echo "來源 ${SRC_HOST} 的 DNS 已不存在（舊儲存已移除），略過複製"
  exit 0
fi

src() { clickhouse-client --host "${SRC_HOST}" --user default "$@"; }
dst() { clickhouse-client --host "${DST_HOST}" --user default "$@"; }

wait_ready() {
  local name="$1" fn="$2" n=0
  until "${fn}" --query "SELECT 1" >/dev/null 2>&1; do
    n=$((n + 1))
    if [ "${n}" -ge 60 ]; then
      echo "✗ ${name} 五分鐘內仍連不上" >&2
      exit 1
    fi
    sleep 5
  done
}

wait_ready "來源 ${SRC_HOST}" src
wait_ready "目標 ${DST_HOST}" dst
echo "來源 $(src --query 'SELECT version()')、目標 $(dst --query 'SELECT version()')"

if [ "${WAIT_SECONDS}" -gt 0 ]; then
  echo "等 ${WAIT_SECONDS} 秒，讓舊的 web／worker 結束寫入"
  sleep "${WAIT_SECONDS}"
fi

# 物化視圖需要連同內部表一起處理，這支腳本不支援；Langfuse 的最終 schema 沒有，出現就停。
mv_count="$(src --query "SELECT count() FROM system.tables WHERE database = 'default' AND engine = 'MaterializedView'")"
if [ "${mv_count}" != "0" ]; then
  echo "✗ 來源有 ${mv_count} 個 MaterializedView，這支腳本不處理" >&2
  exit 1
fi

mapfile -t TABLES < <(src --query "SELECT name FROM system.tables WHERE database = 'default' AND engine != 'View' AND NOT is_temporary ORDER BY name")
mapfile -t VIEWS < <(src --query "SELECT name FROM system.tables WHERE database = 'default' AND engine = 'View' ORDER BY name")

echo "── 來源資料量（active parts）"
src --query "SELECT table, sum(rows) AS rows, formatReadableSize(sum(bytes_on_disk)) AS size FROM system.parts WHERE database = 'default' AND active GROUP BY table ORDER BY table FORMAT PrettyCompactMonoBlock"
echo "── 目標磁碟 $(dst --query "SELECT formatReadableSize(free_space) || ' 可用／' || formatReadableSize(total_space) FROM system.disks WHERE name = 'default'")"

create_missing() {
  local t="$1"
  if [ "$(dst --query "SELECT count() FROM system.tables WHERE database = 'default' AND name = '${t}'")" = "0" ]; then
    src --query "SELECT create_table_query FROM system.tables WHERE database = 'default' AND name = '${t}' FORMAT TSVRaw" | dst --multiquery
    echo "+ 建立 ${t}"
  fi
}

for t in "${TABLES[@]}"; do create_missing "${t}"; done
for v in "${VIEWS[@]}"; do create_missing "${v}"; done

# 表的 TTL 運算式（目標表定義的表層 TTL，只認「到期就刪除」這一種；沒有 TTL 回空字串）。
# 其他形式（搬到別的磁碟、GROUP BY、多條規則）過期與否不能只靠一個運算式判斷，直接停下來，
# 不要默默拿錯的標準去比對。
ttl_expr() {
  local t="$1" expr
  expr="$(dst --query "SELECT extract(engine_full, 'TTL (.+?)(?: SETTINGS .*)?\$') FROM system.tables WHERE database = 'default' AND name = '${t}'")"
  if [[ "${expr}" =~ (^|[[:space:]])(TO|GROUP|RECOMPRESS|WHERE|DELETE)([[:space:]]|$) ]]; then
    echo "✗ ${t} 的 TTL（${expr}）不是單純的到期刪除，這支腳本不處理" >&2
    exit 1
  fi
  echo "${expr}"
}

# 表的「唯一鍵」運算式：Replacing／Aggregating 用排序鍵（引擎自己依它去重）；
# 其他引擎的排序鍵不保證唯一，改用 id 欄；兩者都沒有就回空字串。
dedupe_key() {
  local t="$1" engine
  engine="$(dst --query "SELECT engine FROM system.tables WHERE database = 'default' AND name = '${t}'")"
  case "${engine}" in
    Replacing* | Aggregating*)
      dst --query "SELECT sorting_key FROM system.tables WHERE database = 'default' AND name = '${t}'"
      ;;
    *)
      if [ "$(dst --query "SELECT count() FROM system.columns WHERE database = 'default' AND table = '${t}' AND name = 'id'")" != "0" ]; then
        echo "id"
      fi
      ;;
  esac
}

copy_table() {
  local t="$1" engine key ttl where=""
  engine="$(dst --query "SELECT engine FROM system.tables WHERE database = 'default' AND name = '${t}'")"
  key="$(dedupe_key "${t}")"
  ttl="$(ttl_expr "${t}")"
  case "${engine}" in
    Replacing* | Aggregating*) ;;
    *)
      if [ -n "${key}" ]; then
        # GLOBAL：子查詢要在目標端執行再把集合送到來源；不加 GLOBAL 會在來源端對它自己的同名表比對，什麼都不會複製。
        where="WHERE (${key}) GLOBAL NOT IN (SELECT ${key} FROM default.${t})"
      elif [ "$(dst --query "SELECT count() FROM default.${t}")" != "0" ]; then
        echo "= ${t}（${engine}，沒有 id 欄且目標已有資料）略過"
        return
      fi
      ;;
  esac
  # 過期的列不複製（目標的 TTL 反正會刪）；一小時的餘裕留給驗證，複製這裡只排除已經過期的。
  if [ -n "${ttl}" ]; then
    if [ -n "${where}" ]; then where="${where} AND (${ttl}) > now()"; else where="WHERE (${ttl}) > now()"; fi
  fi
  local started=${SECONDS}
  # 單一區塊大小設小：observations 的 input／output 欄位很寬，預設一百萬列的區塊會超過記憶體上限。
  dst --multiquery --param_src_pw "${CLICKHOUSE_PASSWORD}" <<SQL
INSERT INTO default.${t}
SELECT * FROM remote('${SRC_HOST}:9000', default.${t}, 'default', {src_pw:String})
${where}
SETTINGS max_threads = 2, max_insert_threads = 1, max_block_size = 8192,
         min_insert_block_size_rows = 100000, min_insert_block_size_bytes = 67108864
SQL
  echo "→ ${t}（${engine}）完成，$((SECONDS - started)) 秒"
}

for t in "${TABLES[@]}"; do copy_table "${t}"; done

# 驗證：來源每個排序鍵都要在目標找得到。來源仍有寫入時，數量可能差幾筆（目標比來源少）；
# 目標比來源多是切換後新寫入的資料。STRICT=true（來源已停寫）時，目標少於來源就失敗。
# 有 TTL 的表只比「一小時後仍未過期」的列：已過期的目標不會留，剛好在複製與驗證之間過期的也不算缺。
echo "── 驗證（不重複排序鍵的數量；有 TTL 的表只比一小時後仍未過期的列）"
bad=0
for t in "${TABLES[@]}"; do
  key="$(dedupe_key "${t}")"
  if [ -n "${key}" ]; then
    expr="uniqExact(cityHash64(${key}))"
  else
    expr="count()"
  fi
  ttl="$(ttl_expr "${t}")"
  where=""
  if [ -n "${ttl}" ]; then where="WHERE (${ttl}) > now() + INTERVAL 1 HOUR"; fi
  s="$(src --query "SELECT ${expr} FROM default.${t} ${where}" || echo "?")"
  d="$(dst --query "SELECT ${expr} FROM default.${t} ${where}" || echo "?")"
  if [ "${s}" = "?" ] || [ "${d}" = "?" ] || [ "${d}" -lt "${s}" ]; then
    flag="差異"
    bad=$((bad + 1))
  else
    flag="ok"
  fi
  echo "${t}: 來源 ${s}、目標 ${d} [${flag}]"
done

if [ "${bad}" -gt 0 ]; then
  if [ "${STRICT}" = "true" ]; then
    echo "✗ ${bad} 張表目標少於來源" >&2
    exit 1
  fi
  echo "⚠ ${bad} 張表目標少於來源（來源仍有寫入時是預期內；下一次複製會補上）"
fi
echo "✓ 複製完成"
