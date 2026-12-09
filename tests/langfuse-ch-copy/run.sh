#!/usr/bin/env bash
# apps/base/langfuse/clickhouse/copy.sh 的迴歸測試：在兩個官方 ClickHouse 容器之間實跑，
# 重現「來源留著已過期的列，目標（26.x）在 INSERT 時就把過期列刪掉，嚴格驗證因此失敗」。
#
# 為什麼這樣測：26.8 的 INSERT 會立刻套 TTL（已過期的列根本寫不進去），而舊的 25.2 只在背景 merge
# 清過期列，兩次 merge 之間來源一直留著一批。複製後兩邊的列數就差這一批，與資料有沒有遺失無關
# （2026-12-09 測試區切換的 wave 1 因此失敗，見 docs/decisions.md D31）。來源這邊用
# `SYSTEM STOP TTL MERGES` 模擬舊版留著過期列的狀態。
#
# 本機：bash tests/langfuse-ch-copy/run.sh        （需要 docker，第一次會拉約 500 MB 的映像）
# 映像取自複製 Job 實際使用的那一張，不另外釘一份。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COPY_SH="${COPY_SH:-${ROOT}/apps/base/langfuse/clickhouse/copy.sh}"
IMG="$(grep -o 'clickhouse/clickhouse-server:[^ ]*@sha256:[0-9a-f]*' "${ROOT}/apps/base/langfuse/job-clickhouse-copy.yaml" | head -1)"
[ -n "${IMG}" ] || { echo "找不到複製 Job 的 ClickHouse 映像" >&2; exit 2; }

PW="test-only-$$"
ID="lfch-copy-test-$$"
NET="${ID}-net"
SRC="${ID}-src"
DST="${ID}-dst"

cleanup() {
  docker rm -f -v "${SRC}" "${DST}" >/dev/null 2>&1 || true
  docker network rm "${NET}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

q() { docker exec -e CLICKHOUSE_PASSWORD="${PW}" "$1" clickhouse-client --multiquery --query "$2"; }

docker network create "${NET}" >/dev/null
for pair in "${SRC}:src" "${DST}:dst"; do
  docker run -d --name "${pair%%:*}" --network "${NET}" --network-alias "${pair##*:}" \
    -e CLICKHOUSE_PASSWORD="${PW}" "${IMG}" >/dev/null
done
for c in "${SRC}" "${DST}"; do
  n=0
  until q "${c}" "SELECT 1" >/dev/null 2>&1; do
    n=$((n + 1))
    [ "${n}" -lt 90 ] || { echo "${c} 起不來" >&2; docker logs "${c}" 2>&1 | tail -20 >&2; exit 2; }
    sleep 1
  done
done
docker cp "${COPY_SH}" "${DST}:/copy.sh"

TTL="TTL toDateTime(timestamp) + INTERVAL 90 DAY"
# Replacing 引擎＋TTL（像 traces）、純 MergeTree 有 id＋TTL（像帶 TTL 的 event_log）、
# Replacing 沒有 TTL（像 project_environments）、純 MergeTree 沒有 id＋TTL（走 count() 驗證）。
q "${SRC}" "
CREATE TABLE default.traces (id String, project_id String, timestamp DateTime64(3), event_ts DateTime64(3), is_deleted UInt8)
  ENGINE = ReplacingMergeTree(event_ts, is_deleted) PARTITION BY toYYYYMM(timestamp) ORDER BY (project_id, toDate(timestamp), id) ${TTL};
CREATE TABLE default.events (id String, project_id String, timestamp DateTime64(3))
  ENGINE = MergeTree ORDER BY (project_id, timestamp) ${TTL};
CREATE TABLE default.plain (id String, project_id String, timestamp DateTime64(3), event_ts DateTime64(3), is_deleted UInt8)
  ENGINE = ReplacingMergeTree(event_ts, is_deleted) ORDER BY (project_id, id);"
# 來源逐表停掉 TTL merge（不帶表名的 STOP 只作用在當下已存在的表）：模擬舊版留著已過期的列。
for t in traces events plain; do q "${SRC}" "SYSTEM STOP TTL MERGES default.${t}"; done

# seed <table> <有效列數> <已過期列數> <一小時內到期的列數>
seed() {
  local t="$1" valid="$2" expired="$3" soon="$4" cols
  case "${t}" in
    traces | plain) cols="id, project_id, timestamp, event_ts, is_deleted" ;;
    *) cols="id, project_id, timestamp" ;;
  esac
  local sel="SELECT concat('${t}-', toString(number)) AS id, 'p' AS project_id, ts AS timestamp, now64(3) AS event_ts, toUInt8(0) AS is_deleted FROM (SELECT number, CASE WHEN number < ${valid} THEN now() - INTERVAL 1 DAY WHEN number < ${valid} + ${expired} THEN now() - INTERVAL 100 DAY ELSE now() - INTERVAL 90 DAY + INTERVAL 30 MINUTE END AS ts FROM numbers(${valid} + ${expired} + ${soon}))"
  q "${SRC}" "INSERT INTO default.${t} (${cols}) SELECT ${cols} FROM (${sel})"
}
seed traces 100 7 3
seed events 20 5 2
q "${SRC}" "INSERT INTO default.plain SELECT concat('plain-', toString(number)), 'p', toDateTime64('2020-01-01 00:00:00', 3), now64(3), 0 FROM numbers(10)"

FAILED=0
check() { # check <說明> <實際> <預期>
  if [ "$2" = "$3" ]; then echo "  ✓ $1"; else echo "  ✗ $1：實際 $2、預期 $3"; FAILED=$((FAILED + 1)); fi
}
run_copy() { # run_copy <STRICT> → 輸出在 $OUT，回傳 copy.sh 的結束碼
  OUT="$(mktemp)"
  set +e
  docker exec -e SRC_HOST=src -e DST_HOST=dst -e STRICT="$1" -e CLICKHOUSE_PASSWORD="${PW}" "${DST}" bash /copy.sh >"${OUT}" 2>&1
  RC=$?
  set -e
}
expired_in() { q "$1" "SELECT countIf(timestamp < now() - INTERVAL 90 DAY) FROM default.$2"; }
rows_in() { q "$1" "SELECT uniqExact(id) FROM default.$2"; }

echo "▶ 情境 1：來源留著過期列，目標 TTL 正常運作，嚴格驗證要通過"
check "來源確實留著過期列（traces 7、events 5）" "$(expired_in "${SRC}" traces)/$(expired_in "${SRC}" events)" "7/5"
run_copy true
check "STRICT=true 的結束碼" "${RC}" "0"
check "目標 traces：100 筆有效＋3 筆一小時內到期的都要在" "$(rows_in "${DST}" traces)" "103"
check "目標 events：20 筆有效＋2 筆一小時內到期的都要在" "$(rows_in "${DST}" events)" "22"
check "沒有 TTL 的表照常整張複製（包含 2020 年的列）" "$(rows_in "${DST}" plain)" "10"
[ "${RC}" = "0" ] || { echo "--- copy.sh 輸出 ---"; tail -20 "${OUT}"; }

echo "▶ 情境 2：目標停掉 TTL，過期列不該被複製（不靠目標 TTL 清掉）"
for t in traces events plain; do q "${DST}" "DROP TABLE default.${t} SYNC"; done
for t in traces events plain; do
  q "${DST}" "$(q "${SRC}" "SELECT create_table_query FROM system.tables WHERE database = 'default' AND name = '${t}' FORMAT TSVRaw")"
  q "${DST}" "SYSTEM STOP TTL MERGES default.${t}"
done
run_copy true
check "STRICT=true 的結束碼" "${RC}" "0"
check "目標 traces 沒有過期列" "$(expired_in "${DST}" traces)" "0"
check "目標 events 沒有過期列" "$(expired_in "${DST}" events)" "0"
for t in traces events plain; do q "${DST}" "SYSTEM START TTL MERGES default.${t}"; done

echo "▶ 情境 3：沒有 id 欄的表（用 count() 驗證）"
q "${SRC}" "CREATE TABLE default.noid (project_id String, timestamp DateTime64(3)) ENGINE = MergeTree ORDER BY (project_id, timestamp) ${TTL}"
q "${SRC}" "INSERT INTO default.noid SELECT 'p', if(number < 10, now() - INTERVAL 1 DAY, now() - INTERVAL 100 DAY) FROM numbers(14)"
# 目標已經有資料：copy.sh 會略過這張表（沒有 id 無法安全補差量），驗證才能看出缺列。
q "${DST}" "CREATE TABLE default.noid (project_id String, timestamp DateTime64(3)) ENGINE = MergeTree ORDER BY (project_id, timestamp) ${TTL}"
q "${DST}" "INSERT INTO default.noid SELECT 'p', now() - INTERVAL 1 DAY FROM numbers(10)"
run_copy true
check "目標有全部 10 筆有效列、來源另有 4 筆過期列：嚴格驗證通過" "${RC}" "0"
q "${DST}" "TRUNCATE TABLE default.noid; INSERT INTO default.noid SELECT 'p', now() - INTERVAL 1 DAY FROM numbers(6)"
run_copy true
check "目標只有 6 筆、缺 4 筆有效列：嚴格驗證要失敗" "${RC}" "1"
grep -q '目標少於來源' "${OUT}" && echo "  ✓ 失敗訊息說明了原因" || { echo "  ✗ 失敗訊息沒有說明原因"; FAILED=$((FAILED + 1)); }
run_copy false
check "同樣的缺列在 STRICT=false 只警告、結束碼 0" "${RC}" "0"

echo "▶ 情境 4：看不懂的 TTL 形式要停下來，不能拿錯的標準比對"
q "${SRC}" "DROP TABLE default.noid SYNC"
q "${DST}" "DROP TABLE default.noid SYNC"
q "${SRC}" "CREATE TABLE default.odd (id String, timestamp DateTime64(3)) ENGINE = MergeTree ORDER BY id TTL toDateTime(timestamp) + INTERVAL 90 DAY DELETE WHERE id != ''"
run_copy false
check "結束碼" "${RC}" "1"
grep -q 'odd 的 TTL' "${OUT}" && echo "  ✓ 訊息指出是哪張表" || { echo "  ✗ 訊息沒有指出是哪張表"; FAILED=$((FAILED + 1)); }

echo
if [ "${FAILED}" -ne 0 ]; then
  echo "✗ ${FAILED} 項不符"
  exit 1
fi
echo "✓ 全部符合"
