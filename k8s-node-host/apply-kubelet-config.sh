#!/usr/bin/env bash
# 在 k3s 節點**本機**套用 kubelet/ 底下的 drop-in（用 root 執行）。完整脈絡與安全順序見同層 README。
#
#   sudo bash apply-kubelet-config.sh <staging-server|twcc> preflight   # 唯讀：檢查並印出現況
#   sudo bash apply-kubelet-config.sh <staging-server|twcc> apply       # 階段一（空間夠就連階段二）＋重啟 k3s
#   sudo bash apply-kubelet-config.sh <staging-server|twcc> phase2      # 補上磁碟驅逐門檻＋重啟 k3s
#   sudo bash apply-kubelet-config.sh <staging-server|twcc> verify      # 唯讀：讀 configz 驗收
#   sudo bash apply-kubelet-config.sh <staging-server|twcc> rollback [時間戳]  # 還原 apply 前的狀態＋重啟 k3s
#   sudo bash apply-kubelet-config.sh staging-server swapoff            # 關閉 staging 的 swap（見 README）
#
# 重啟 k3s 不會停掉 pod：k3s 官方說明 service 停止時 container 照常執行
# （https://docs.k3s.io/upgrades/killall）。停頓的是 API server／controller／kubelet 本身，
# 約 30–90 秒內 kubectl、排程、探針狀態回報暫停。
set -euo pipefail

PROFILE="${1:-}"
ACTION="${2:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC_NODE="$HERE/kubelet/$PROFILE/50-chepb-node.conf"
SRC_DISK="$HERE/kubelet/60-chepb-disk-eviction.conf"
CONFIG=/etc/rancher/k3s/config.yaml
BACKUP_ROOT=/root/k3s-kubelet-config-backup

# 由本目錄 drop-in 取代、必須從 config.yaml 的 kubelet-arg 移除的旗標（旗標優先序高於 drop-in）。
FLAG_KEYS='system-reserved|kube-reserved|eviction-hard|eviction-soft|eviction-soft-grace-period|image-gc-high-threshold|image-gc-low-threshold|minimum-image-ttl-duration'
LIST_ITEM_RE="^[[:space:]]*-[[:space:]]*[\"']?(${FLAG_KEYS})="

# 階段門檻（可用空間 %，kubelet 的算法：statfs f_bavail / f_blocks，等同 df 的 avail/size）
PHASE1_MIN_AVAIL=10   # 階段一後生效的是 k3s 預設硬門檻 5%，留 5% 餘裕
PHASE2_MIN_IMAGEFS=25 # 60-chepb-disk-eviction.conf 的 imagefs 軟門檻 20% ＋ 5%
PHASE2_MIN_NODEFS=20  # 同檔 nodefs 軟門檻 15% ＋ 5%

die() { echo "✗ $*" >&2; exit 1; }
say() { echo "── $*"; }

[[ $EUID -eq 0 ]] || die "請用 root 執行（sudo bash $0 ...）"
case "$PROFILE" in staging-server|twcc) ;; *) die "第一個參數必須是 staging-server 或 twcc";; esac
[[ -f "$SRC_NODE" && -f "$SRC_DISK" ]] || die "找不到 drop-in 來源檔（$SRC_NODE / $SRC_DISK）"

# ── 找出這台節點 kubelet 真正在讀的 drop-in 目錄 ───────────────────────────────
# k3s 把它放在 <data-dir>/agent/etc/kubelet.conf.d，並在每次啟動時重寫 00-k3s-defaults.conf。
# 正式區 data-dir 是 /data/rancher/k3s——寫死預設路徑會靜默失效，所以一律從節點反查。
resolve_dropin_dir() {
  local found=() d
  for d in /data/rancher/k3s /var/lib/rancher/k3s; do
    [[ -f "$d/agent/etc/kubelet.conf.d/00-k3s-defaults.conf" ]] && found+=("$d")
  done
  [[ ${#found[@]} -ge 1 ]] || die "兩個候選 data-dir 都沒有 agent/etc/kubelet.conf.d/00-k3s-defaults.conf"
  if [[ ${#found[@]} -gt 1 ]]; then
    # 兩處都有（曾經換過 data-dir）：取 00 檔最新的那個，且它必須在本次 k3s 啟動之後才被寫過
    d=$(ls -t "${found[0]}/agent/etc/kubelet.conf.d/00-k3s-defaults.conf" \
              "${found[1]}/agent/etc/kubelet.conf.d/00-k3s-defaults.conf" | head -1)
    found=("${d%/agent/etc/kubelet.conf.d/00-k3s-defaults.conf}")
    echo "⚠ 兩個 data-dir 都有 00-k3s-defaults.conf，取最新者：${found[0]}" >&2
  fi
  DATA_DIR="${found[0]}"
  DROPIN="$DATA_DIR/agent/etc/kubelet.conf.d"
  local started mtime raw_ts
  # systemctl 印出的時區縮寫（如 CST）本身有歧義——GNU date 對它有一份固定對照表，
  # 台北的 CST（+8）在這張表上會被解成美國中部 CST（-6），日期直接跳到 14 小時後。
  # 系統 /etc/localtime 本來就是正確時區（timedatectl 可查），字串裡不帶縮寫時 date
  # 才會用它解讀，所以先把尾端的時區縮寫剝掉再丟給 date。
  raw_ts=$(systemctl show k3s -p ActiveEnterTimestamp --value)
  started=$(date -d "${raw_ts% *}" +%s 2>/dev/null || echo 0)
  mtime=$(stat -c %Y "$DROPIN/00-k3s-defaults.conf")
  (( mtime + 5 >= started )) || die "$DROPIN/00-k3s-defaults.conf 比 k3s 本次啟動還舊，不是 kubelet 正在讀的目錄"
}

avail_pct() { df -B1 --output=size,avail "$1" | awk 'NR==2 { printf "%d", $2 * 100 / $1 }'; }

node_name() { k3s kubectl get nodes -o jsonpath='{.items[0].metadata.name}'; }

check_flag_locations() {
  # 旗標只能出現在 config.yaml 的 kubelet-arg 清單項目，其他位置（config.yaml.d、systemd unit、
  # env 檔）或其他寫法一律中止，交人工處理——這支腳本只做逐行刪除，不猜 YAML 結構。
  local total items other
  total=$(grep -cE "(${FLAG_KEYS})=" "$CONFIG" || true)
  items=$(grep -cE "$LIST_ITEM_RE" "$CONFIG" || true)
  [[ "$total" == "$items" ]] || die "$CONFIG 有 ${total} 行提到這些旗標，但只有 ${items} 行是標準清單項目寫法，請人工處理"
  other=$(grep -lE "(${FLAG_KEYS})=" /etc/rancher/k3s/config.yaml.d/*.yaml /etc/systemd/system/k3s.service.env 2>/dev/null || true)
  [[ -z "$other" ]] || die "以下檔案也設定了這些旗標，請先人工移除：$other"
  if systemctl cat k3s 2>/dev/null | grep -qE "(${FLAG_KEYS})="; then
    die "k3s systemd unit 的 ExecStart 帶了這些旗標，請先人工移除"
  fi
  FLAG_LINES="$items"
}

print_state() {
  say "k3s：$(k3s --version | head -1)；啟動於 $(systemctl show k3s -p ActiveEnterTimestamp --value)"
  say "drop-in 目錄：$DROPIN"
  ls -l --time-style=long-iso "$DROPIN"
  say "$CONFIG 中將被移除的 kubelet-arg（${FLAG_LINES} 行）"
  grep -nE "$LIST_ITEM_RE" "$CONFIG" || echo "（無）"
  say "可用空間（kubelet 算法）"
  echo "imagefs $DATA_DIR/agent/containerd：$(avail_pct "$DATA_DIR/agent/containerd")%"
  echo "nodefs  /var/lib/kubelet：$(avail_pct /var/lib/kubelet)%"
  df -h "$DATA_DIR/agent/containerd" /var/lib/kubelet
  say "swap"
  swapon --show || true
  say "節點已配置資源（重啟後 kubelet 會以新 allocatable 重新准入既有 pod，requests 必須放得下）"
  k3s kubectl describe node "$(node_name)" | sed -n '/^Allocatable:/,/^System Info:/p;/^Allocated resources:/,/^Events:/p'
}

restart_and_wait() {
  say "重啟 k3s（$(date -Is)）"
  systemctl restart k3s
  # 只看 Ready 不夠：重啟在 40 秒節點租約內完成時，API 上的 Ready 從頭到尾都是舊的 True。
  # 要等 kubelet 自己的 configz 端點回應（代表新 kubelet 已起來）且 Ready=True。
  local n i ready
  for i in $(seq 1 36); do
    sleep 5
    n=$(node_name 2>/dev/null || true)
    [[ -n "$n" ]] || continue
    k3s kubectl get --raw "/api/v1/nodes/$n/proxy/configz" >/dev/null 2>&1 || continue
    ready=$(k3s kubectl get node "$n" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)
    [[ "$ready" == "True" ]] && { say "kubelet 已回應且節點 Ready（約 $((i * 5)) 秒）"; return 0; }
  done
  die "3 分鐘內節點沒有回到 Ready，請看 journalctl -u k3s -n 200 --no-pager"
}

verify() {
  local n
  n=$(node_name)
  k3s kubectl get --raw "/api/v1/nodes/$n/proxy/configz" | python3 -c '
import json, sys
kc = json.load(sys.stdin)["kubeletconfig"]
for k in ["systemReserved", "kubeReserved", "evictionHard", "evictionSoft", "evictionSoftGracePeriod",
          "evictionMinimumReclaim", "evictionMaxPodGracePeriod", "imageGCHighThresholdPercent",
          "imageGCLowThresholdPercent", "imageMinimumGCAge", "imageMaximumGCAge",
          "protectKernelDefaults", "failSwapOn", "memorySwap", "featureGates", "tlsCipherSuites",
          "streamingConnectionIdleTimeout"]:
    print(f"{k}: {json.dumps(kc.get(k))}")
bad = []
if kc.get("imageMinimumGCAge") != "2m0s": bad.append("imageMinimumGCAge")
if kc.get("evictionHard", {}).get("memory.available") != "2Gi": bad.append("evictionHard.memory.available")
if not kc.get("protectKernelDefaults"): bad.append("protectKernelDefaults")
if bad: sys.exit("✗ configz 與 drop-in 不符：" + ", ".join(bad))
print("✓ configz 已反映 drop-in")
'
  local args
  args=$(k3s kubectl get node "$n" -o jsonpath='{.metadata.annotations.k3s\.io/node-args}')
  if grep -qE "(${FLAG_KEYS})=" <<<"$args"; then die "k3s.io/node-args 仍帶著被取代的旗標"; fi
  say "節點狀況"
  k3s kubectl get node "$n" -o jsonpath='{range .status.conditions[*]}{.type}={.status} {end}{"\n"}'
  k3s kubectl get node "$n" -o jsonpath='allocatable: {.status.allocatable}{"\n"}'
}

backup() {
  TS=$(date +%Y%m%d-%H%M%S)
  mkdir -p "$BACKUP_ROOT/$TS/kubelet.conf.d"
  cp -a "$CONFIG" "$BACKUP_ROOT/$TS/config.yaml"
  cp -a "$DROPIN/." "$BACKUP_ROOT/$TS/kubelet.conf.d/"
  echo "$DROPIN" > "$BACKUP_ROOT/$TS/DROPIN_DIR"
  say "已備份到 $BACKUP_ROOT/$TS"
}

remove_flags() {
  local tmp
  tmp=$(mktemp)
  grep -vE "$LIST_ITEM_RE" "$CONFIG" > "$tmp" || true
  local removed=$(( $(wc -l < "$CONFIG") - $(wc -l < "$tmp") ))
  [[ "$removed" == "$FLAG_LINES" ]] || { rm -f "$tmp"; die "預期刪 ${FLAG_LINES} 行、實際 ${removed} 行，未改動 $CONFIG"; }
  if python3 -c 'import yaml' 2>/dev/null; then
    python3 -c 'import sys, yaml; yaml.safe_load(open(sys.argv[1]))' "$tmp" || { rm -f "$tmp"; die "刪除後的 config.yaml 解析失敗，未改動"; }
  fi
  diff -u "$CONFIG" "$tmp" || true
  cat "$tmp" > "$CONFIG"   # 保留原檔權限與擁有者
  rm -f "$tmp"
}

resolve_dropin_dir
[[ "$ACTION" == "swapoff" || "$ACTION" == "rollback" ]] || check_flag_locations

case "$ACTION" in
  preflight)
    print_state
    i=$(avail_pct "$DATA_DIR/agent/containerd"); n=$(avail_pct /var/lib/kubelet)
    if (( i < PHASE1_MIN_AVAIL || n < PHASE1_MIN_AVAIL )); then
      echo "✗ 可用空間低於 ${PHASE1_MIN_AVAIL}%，連階段一都不能套（k3s 預設 5% 硬門檻會立刻觸發）"
    elif (( i >= PHASE2_MIN_IMAGEFS && n >= PHASE2_MIN_NODEFS )); then
      echo "✓ 空間足夠：apply 會一次套用階段一＋二（只重啟一次）"
    else
      echo "✓ 可套階段一；階段二（磁碟驅逐門檻）要等 imagefs ≥ ${PHASE2_MIN_IMAGEFS}%、nodefs ≥ ${PHASE2_MIN_NODEFS}% 再跑 phase2"
    fi
    ;;
  apply)
    print_state
    i=$(avail_pct "$DATA_DIR/agent/containerd"); n=$(avail_pct /var/lib/kubelet)
    (( i >= PHASE1_MIN_AVAIL && n >= PHASE1_MIN_AVAIL )) || die "可用空間 imagefs=${i}% nodefs=${n}% 低於 ${PHASE1_MIN_AVAIL}%，中止"
    backup
    install -m 0600 -o root -g root "$SRC_NODE" "$DROPIN/50-chepb-node.conf"
    if (( i >= PHASE2_MIN_IMAGEFS && n >= PHASE2_MIN_NODEFS )); then
      install -m 0600 -o root -g root "$SRC_DISK" "$DROPIN/60-chepb-disk-eviction.conf"
      say "空間足夠，階段二一併放入"
    else
      say "imagefs=${i}% nodefs=${n}%，階段二暫不放入；等 image GC 回收後再跑 phase2"
    fi
    remove_flags
    restart_and_wait
    sleep 20   # 等 kubelet 第一次回報 configz／狀況
    verify
    ;;
  phase2)
    [[ -f "$DROPIN/50-chepb-node.conf" ]] || die "還沒套階段一（$DROPIN/50-chepb-node.conf 不存在）"
    i=$(avail_pct "$DATA_DIR/agent/containerd"); n=$(avail_pct /var/lib/kubelet)
    (( i >= PHASE2_MIN_IMAGEFS && n >= PHASE2_MIN_NODEFS )) \
      || die "可用空間 imagefs=${i}% nodefs=${n}%，未達 ${PHASE2_MIN_IMAGEFS}%／${PHASE2_MIN_NODEFS}%，套下去會立刻 DiskPressure，中止"
    install -m 0600 -o root -g root "$SRC_DISK" "$DROPIN/60-chepb-disk-eviction.conf"
    restart_and_wait
    sleep 20
    verify
    ;;
  verify)
    verify
    ;;
  rollback)
    TS="${3:-$(ls -1 "$BACKUP_ROOT" 2>/dev/null | sort | tail -1)}"
    [[ -n "$TS" && -f "$BACKUP_ROOT/$TS/config.yaml" ]] || die "找不到備份 $BACKUP_ROOT/$TS"
    [[ "$(cat "$BACKUP_ROOT/$TS/DROPIN_DIR")" == "$DROPIN" ]] || die "備份的 drop-in 目錄與目前解析結果不同，請人工處理"
    cat "$BACKUP_ROOT/$TS/config.yaml" > "$CONFIG"
    rm -f "$DROPIN/50-chepb-node.conf" "$DROPIN/60-chepb-disk-eviction.conf"
    say "已還原 $CONFIG 並移除 50／60 drop-in（來源備份 $TS）"
    restart_and_wait
    k3s kubectl get --raw "/api/v1/nodes/$(node_name)/proxy/configz" \
      | python3 -c 'import json,sys; kc=json.load(sys.stdin)["kubeletconfig"]; print({k: kc.get(k) for k in ["evictionHard","imageMinimumGCAge","systemReserved","kubeReserved"]})'
    ;;
  swapoff)
    [[ "$PROFILE" == "staging-server" ]] || die "swapoff 只適用 staging-server（正式區本來就沒有 swap）"
    swapon --show
    cp -a /etc/fstab "/etc/fstab.bak-chepb-$(date +%Y%m%d-%H%M%S)"
    swapoff -a
    # 註解掉 fstab 的 swap 項目（不刪 swap 檔本身，要回復就取消註解再 swapon -a）
    sed -i -E 's|^([^#[:space:]][^[:space:]]*[[:space:]]+[^[:space:]]+[[:space:]]+swap[[:space:]].*)$|# chepb swapoff: \1|' /etc/fstab
    systemctl daemon-reload   # 讓 systemd-fstab-generator 不再產生 swap unit
    grep -nE 'swap' /etc/fstab || true
    [[ -z "$(swapon --show --noheadings)" ]] || die "仍有 swap 啟用中（可能來自 fstab 以外的 .swap unit／zram），請人工處理"
    free -h
    say "swap 已關閉；kubelet 在下一次 k3s 重啟後才會更新節點的 swap 容量回報"
    ;;
  *)
    die "未知動作：$ACTION"
    ;;
esac
