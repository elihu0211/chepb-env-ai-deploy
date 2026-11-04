#!/usr/bin/env bash
# sync-node-capacity.sh
# 
# 當單節點實體主機擴充硬體（例如加裝記憶體、換更大規格主機）時，
# 自動從叢集即時讀取節點真實 Allocatable CPU 與 Memory，
# 並自動更新 capacity profile 與 ResourceQuota，達成全自動 GitOps 閉環。
#
# 用法：
#   scripts/ops/sync-node-capacity.sh staging ssh <ssh-host>
#   scripts/ops/sync-node-capacity.sh staging context <kubectl-context>
#   scripts/ops/sync-node-capacity.sh prod ssh <ssh-host>
#   scripts/ops/sync-node-capacity.sh prod context <kubectl-context>
#
# 執行流程：
#   1. 唯讀查詢節點實體 Allocatable 規格
#   2. 更新 capacity/{staging-server,twcc-prod}.yaml
#   3. 自動觸發 check-{staging,prod}-quota-headroom.py --write 重新推導配額
#   4. 跑驗證門禁確認無任何漂移或語法錯誤

set -euo pipefail

usage() {
  echo "用法：$0 <staging|prod> <ssh|context> <ssh-host|kubectl-context>" >&2
  exit 2
}

[[ $# -eq 3 && -n "$3" ]] || usage
ENV=$1
MODE=$2
TARGET=$3

case "$ENV" in
  staging)
    PROFILE="capacity/staging-server.yaml"
    GATE_SCRIPT="ci/scripts/check-staging-quota-headroom.py"
    ;;
  prod)
    PROFILE="capacity/twcc-prod.yaml"
    GATE_SCRIPT="ci/scripts/check-prod-quota-headroom.py"
    ;;
  *)
    echo "環境參數必須為 staging 或 prod" >&2
    usage
    ;;
esac

case "$MODE" in
  ssh)
    kc() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$TARGET" sudo -n kubectl "$@"; }
    ;;
  context)
    kc() { kubectl --context "$TARGET" "$@"; }
    ;;
  *) usage ;;
esac

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

echo "[sync-node-capacity] [$ENV] 連線至叢集查詢節點真實 Allocatable..."
NODE_DATA=$(kc get nodes -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.allocatable.cpu}{" "}{.status.allocatable.memory}{"\n"}{end}' | head -n 1)

if [[ -z "$NODE_DATA" ]]; then
  echo "[sync-node-capacity] ERROR: 無法取得節點容量資訊！" >&2
  exit 1
fi

NODE_NAME=$(echo "$NODE_DATA" | awk '{print $1}')
ALLOC_CPU=$(echo "$NODE_DATA" | awk '{print $2}')
ALLOC_MEM=$(echo "$NODE_DATA" | awk '{print $3}')

echo "[sync-node-capacity] [$ENV] 節點: $NODE_NAME | Allocatable CPU: $ALLOC_CPU | Allocatable Memory: $ALLOC_MEM"

# 透過 Python 安全更新 YAML profile 的 spec.allocatable
python3 -c "
import yaml

profile_path = '$REPO_ROOT/$PROFILE'
with open(profile_path, 'r') as f:
    data = yaml.safe_load(f)

old_cpu = data['spec']['allocatable'].get('cpu')
old_mem = data['spec']['allocatable'].get('memory')

data['spec']['allocatable']['cpu'] = '$ALLOC_CPU'
data['spec']['allocatable']['memory'] = '$ALLOC_MEM'

with open(profile_path, 'w') as f:
    yaml.dump(data, f, sort_keys=False, allow_unicode=True)

print(f'[sync-node-capacity] [$ENV] Capacity profile 已更新: CPU {old_cpu} -> $ALLOC_CPU, Memory {old_mem} -> $ALLOC_MEM')
"

echo "[sync-node-capacity] [$ENV] 執行配額自動推導 (--write)..."
python3 "$GATE_SCRIPT" --write

echo "[sync-node-capacity] [$ENV] 驗證推導結果..."
python3 "$GATE_SCRIPT"

echo "[sync-node-capacity] [$ENV] OK! 節點實體容量已成功同步並推導完畢，可直接 commit 變更。"
