#!/usr/bin/env bash
# 手動執行：還原 kb.documents 裡 `_E4_B8_83` 形式逸出的文件名稱（app 倉
# `python -m chepb.cli.rename_kb_escaped_documents`），並把這些文件排入重新解析。
# 不經 Argo CD、不屬於任何 CI／排程流程；只有人在終端機上執行才會建立 Job。
#
# 用法：
#   scripts/ops/run-rename-kb-escaped-documents.sh <prod|staging> [--dataset <名稱>]... [--image <tag|完整映像>] [--apply]
#
#   不帶 --apply  乾跑：Job 以 --dry-run 執行，只印報告，不寫任何東西（預設）。
#   --apply       改名、重算 name_bigrams、排入重新解析（同一交易、冪等）。執行前會印出
#                 context／namespace／映像／參數，並要求輸入 namespace 名稱確認；
#                 非互動終端機（stdin 不是 tty）一律拒絕。
#   --dataset     知識庫名稱，可重複；預設只有 chepb-kb-waste。
#   --image       backend 映像：只給 tag（如 bk-abc1234def56）會補上 registry；含 "/" 視為完整參照
#                 （prod 的映像是 digest 時用這個）。省略時取目標 namespace 裡 CronJob
#                 chepb-enqueue-kb-reparse 目前的映像，也就是該區工作負載正在跑的那張。
#
# 順序：先乾跑、讀報告、確認候選與預期一致，再 --apply。映像必須已含這支 CLI（app 倉 MR !4892
# 合併並建好、該區已上線）；不含時乾跑就會以 No module named 失敗，不會寫入。
#
# 環境對照（kubectl current-context 是共用狀態，會被其他 session 切走，所以一律明指 --context）：
#   prod     context twcc-prod  namespace chepb
#   staging  context envcite-staging    namespace chepb-staging
#   以環境變數 KUBE_CONTEXT 覆寫 context。
#
# 前後的 SELECT 驗證與回退說明見 docs/rename-kb-escaped-documents.md。
# 不自動刪 Job：留給 spec.ttlSecondsAfterFinished（24 小時）回收，期間可讀 log。

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
JOB_MANIFEST="$SCRIPT_DIR/job-rename-kb-escaped-documents.yaml"
IMAGE_SOURCE_CRONJOB="chepb-enqueue-kb-reparse"
DEFAULT_DATASET="chepb-kb-waste"

usage() {
  sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed -e '$d' -e 's/^# \{0,1\}//' >&2
}

die() {
  echo "ERROR: $*" >&2
  exit 1
}

if [[ $# -lt 1 ]]; then
  usage
  exit 2
fi
case "$1" in
  -h | --help)
    usage
    exit 0
    ;;
esac

ENV=$1
shift

APPLY=0
IMAGE_ARG=""
DATASETS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply)
      APPLY=1
      shift
      ;;
    --dataset)
      [[ $# -ge 2 ]] || die "--dataset 需要一個知識庫名稱"
      DATASETS+=("$2")
      shift 2
      ;;
    --image)
      [[ $# -ge 2 ]] || die "--image 需要一個 tag 或完整映像"
      IMAGE_ARG=$2
      shift 2
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      usage
      die "未知參數：$1"
      ;;
  esac
done

case "$ENV" in
  prod)
    CTX="${KUBE_CONTEXT:-twcc-prod}"
    NAMESPACE="chepb"
    # prod 的 backend 映像要到 docs/cutover-github.md 階段 E 才搬到 ghcr.io；之後只留 ghcr.io 那一行。
    REGISTRY="registry.gitlab.com/thuaisse-lab/chepb-1150011621/backend"
    ;;
  staging)
    CTX="${KUBE_CONTEXT:-default}"
    NAMESPACE="chepb-staging"
    REGISTRY="ghcr.io/kmenv/chepb-env-ai/backend"
    ;;
  *) die "ENV 必須是 prod 或 staging，收到：$ENV" ;;
esac

if [[ ${#DATASETS[@]} -eq 0 ]]; then
  DATASETS=("$DEFAULT_DATASET")
fi
# 這些值會被代換進清單：只放行安全字元，擋掉引號、空白與換行。
for d in "${DATASETS[@]}"; do
  [[ "$d" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "知識庫名稱含不允許的字元：$d"
done

[[ -f "$JOB_MANIFEST" ]] || die "找不到 $JOB_MANIFEST"
CONTEXTS=$(kubectl config get-contexts -o name)
grep -Fxq -- "$CTX" <<<"$CONTEXTS" \
  || die "kubectl 沒有 context：$CTX（可用：$(tr '\n' ' ' <<<"$CONTEXTS")）"
K=(kubectl --context "$CTX" --namespace "$NAMESPACE")
"${K[@]}" get serviceaccount chepb-backend >/dev/null \
  || die "context $CTX 的 namespace $NAMESPACE 裡沒有 ServiceAccount chepb-backend，是不是連到錯的叢集？"

if [[ -n "$IMAGE_ARG" ]]; then
  if [[ "$IMAGE_ARG" == */* ]]; then
    IMAGE=$IMAGE_ARG
  else
    [[ "$IMAGE_ARG" =~ ^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$ ]] || die "映像 tag 格式不合：$IMAGE_ARG"
    IMAGE="$REGISTRY:$IMAGE_ARG"
  fi
else
  IMAGE=$("${K[@]}" get cronjob "$IMAGE_SOURCE_CRONJOB" \
    -o jsonpath='{.spec.jobTemplate.spec.template.spec.containers[0].image}')
  [[ -n "$IMAGE" ]] || die "CronJob $IMAGE_SOURCE_CRONJOB 沒有映像；Argo CD 同步了嗎？或改用 --image"
fi
[[ "$IMAGE" =~ ^[A-Za-z0-9._/:@-]+$ ]] || die "映像參照含不允許的字元：$IMAGE"

if ((APPLY)); then
  MODE_FLAG="--apply"
  MODE_NAME="apply"
else
  MODE_FLAG="--dry-run"
  MODE_NAME="dry-run"
fi

ARGS_JSON='['
for d in "${DATASETS[@]}"; do
  ARGS_JSON+="\"--dataset\",\"$d\","
done
ARGS_JSON+="\"$MODE_FLAG\"]"

# apply 與 dry-run 各自留下名稱不同的 Job，之後查 log 分得清；Job 名稱上限 63 字元，這裡 55。
JOB="chepb-rename-kb-escaped-documents-$(date +%Y%m%d-%H%M%S)-${MODE_NAME//-run/}"

cat <<EOF
==> rename-kb-escaped-documents
    環境      : $ENV
    context   : $CTX
    namespace : $NAMESPACE
    映像      : $IMAGE
    參數      : python -m chepb.cli.rename_kb_escaped_documents ${ARGS_JSON}
    模式      : $MODE_NAME
    Job       : $JOB
EOF

if ((APPLY)); then
  [[ -t 0 ]] || die "--apply 需要互動終端機確認（stdin 不是 tty）；這支腳本不能被自動流程執行"
  cat <<EOF

!! --apply 會寫入 $NAMESPACE 的資料庫：
   - kb.documents.name 由逸出形式改回原文，並重算 name_bigrams
   - 文件狀態改 queued，以 backfill 優先序排入重新解析（parse-worker 會整份重切、重算嵌入）
   - 還在 queued／parsing／deferred 的文件與撞名的文件會被跳過，不改
   確認已先乾跑並讀過報告。
EOF
  read -r -p "輸入 namespace 名稱 '$NAMESPACE' 確認寫入，其他任何輸入都會中止：" ANSWER
  [[ "$ANSWER" == "$NAMESPACE" ]] || die "未確認，已中止；沒有建立任何東西"
fi

on_interrupt() {
  echo "" >&2
  echo "==> 已中斷等待；Job 仍在叢集執行。" >&2
  echo "    看 log：${K[*]} logs job/$JOB" >&2
  echo "    要停止：${K[*]} delete job/$JOB" >&2
  exit 130
}
trap on_interrupt INT TERM

sed \
  -e "s|JOB_NAME_PLACEHOLDER|$JOB|g" \
  -e "s|BACKEND_IMAGE_PLACEHOLDER|$IMAGE|g" \
  -e "s|ARGS_PLACEHOLDER|$ARGS_JSON|g" \
  "$JOB_MANIFEST" \
  | "${K[@]}" create -f -

echo "==> Job 已建立。看 log：${K[*]} logs -f job/$JOB"

# 等 Job 完成或失敗；最長等待由 spec.activeDeadlineSeconds（3600 秒）決定，這裡多留緩衝。
# SECONDS 歸零：確認提示等人輸入的時間不算進等待上限。
STATE=""
SECONDS=0
while true; do
  STATE=$("${K[@]}" get job "$JOB" \
    -o jsonpath='{range .status.conditions[*]}{.type}={.status} {end}' 2>/dev/null || true)
  case "$STATE" in
    *Complete=True*)
      STATE="Complete"
      break
      ;;
    *Failed=True*)
      STATE="Failed"
      break
      ;;
  esac
  if ((SECONDS > 3900)); then
    STATE="Timeout"
    break
  fi
  if ((SECONDS % 30 < 5)); then
    echo "    ... 等待中（${SECONDS}s）"
  fi
  sleep 5
done

echo "==> Job 結果：$STATE"
echo "----- log（stdout 的 JSON 報告；Loki 也收得到） -----"
"${K[@]}" logs "job/$JOB" || echo "（讀不到 log：pod 可能卡在拉映像，用 ${K[*]} describe job/$JOB 查）" >&2
echo "------------------------------------------------------"

if [[ "$STATE" != "Complete" ]]; then
  echo "ERROR: Job 沒有成功完成（$STATE）。寫入以文件為單位、冪等，看過 log 後可重跑。" >&2
  exit 1
fi

if ((APPLY)); then
  cat <<EOF
==> 已寫入。接著照 docs/rename-kb-escaped-documents.md：
    1. 等 parse-worker 把這批文件解析完（kb.documents.status 回 succeeded）。
    2. 跑「重新解析之後」的 SELECT：kb.documents 與 kb.chunks.context_header 的逸出名稱都該是 0。
EOF
else
  cat <<EOF
==> 乾跑完成，沒有寫入任何東西。確認報告中的候選與預期一致後，加 --apply 重跑。
EOF
fi
