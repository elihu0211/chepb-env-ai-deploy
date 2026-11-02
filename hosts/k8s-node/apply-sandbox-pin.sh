#!/usr/bin/env bash
# 在 k3s 節點**本機**把 sandbox（pause）映像設成 containerd 認得的 pinned（用 root 執行）。
# 成因與判準見同層 README「sandbox 映像的 pinned」。
#
#   sudo bash apply-sandbox-pin.sh preflight   # 唯讀：印出現況與將要做的事
#   sudo bash apply-sandbox-pin.sh apply       # 寫 config.yaml → 重啟 k3s → 重新 pull 補標籤 → 驗收
#   sudo bash apply-sandbox-pin.sh verify      # 唯讀：驗 config.toml 與映像的 pinned 標籤
#   sudo bash apply-sandbox-pin.sh rollback [時間戳]   # 還原 apply 前的 config.yaml＋重啟 k3s
#
# 不需要節點名稱參數：要寫的值從這台節點自己的 containerd config.toml 讀出再補全 registry，
# 不在 repo 手寫一份 pause 版本（各 k3s 版本的預設 pause tag 不同，手寫的值必然會分岔）。
#
# 重啟 k3s 不會停掉 pod，只暫停 API server／controller／kubelet 約 30–90 秒，
# 與 apply-kubelet-config.sh 相同（https://docs.k3s.io/upgrades/killall）。
set -euo pipefail

ACTION="${1:-}"
CONFIG=/etc/rancher/k3s/config.yaml
BACKUP_ROOT=/root/k3s-pause-image-backup
CRICTL="k3s crictl"

die() { echo "✗ $*" >&2; exit 1; }
say() { echo "── $*"; }

[[ $EUID -eq 0 ]] || die "請用 root 執行（sudo bash $0 ...）"
case "$ACTION" in preflight|apply|verify|rollback) ;; *) die "動作必須是 preflight／apply／verify／rollback";; esac

# ── config.toml 的位置：k3s 每次啟動都重寫它，data-dir 各機不同（正式區在 /data/rancher/k3s）──
resolve_containerd_toml() {
  local found=() d
  for d in /data/rancher/k3s /var/lib/rancher/k3s; do
    [[ -f "$d/agent/etc/containerd/config.toml" ]] && found+=("$d/agent/etc/containerd/config.toml")
  done
  [[ ${#found[@]} -ge 1 ]] || die "兩個候選 data-dir 都沒有 agent/etc/containerd/config.toml"
  TOML=$(ls -t "${found[@]}" | head -1)
  # systemctl 印出的時區縮寫有歧義（CST 會被 GNU date 解成美國中部），剝掉再解讀，理由同 apply-kubelet-config.sh
  local raw_ts started mtime
  raw_ts=$(systemctl show k3s -p ActiveEnterTimestamp --value)
  started=$(date -d "${raw_ts% *}" +%s 2>/dev/null || echo 0)
  mtime=$(stat -c %Y "$TOML")
  (( mtime + 5 >= started )) || die "$TOML 比 k3s 本次啟動還舊，不是 containerd 正在讀的設定"
}

# config.toml 目前的 pinned sandbox 名稱
current_sandbox() {
  python3 - "$TOML" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as f:
    c = tomllib.load(f)
try:
    print(c["plugins"]["io.containerd.cri.v1.images"]["pinned_images"]["sandbox"])
except KeyError:
    sys.exit("config.toml 沒有 plugins.'io.containerd.cri.v1.images'.pinned_images.sandbox")
PY
}

# containerd 的 CRI 對 pull 的參照先正規化成 docker.io/…，再與 pinned_images 做**字串全等**比對
# （internal/cri/server/images/image_pull.go 的 getLabels）。所以這裡要寫成同一個正規化形式。
# 規則同 distribution/reference：第一段含 . 或 : 或就是 localhost 才算 registry；否則補 docker.io，
# 單段名稱再補 library/。
qualify() {
  local ref="$1" first
  first="${ref%%/*}"
  if [[ "$ref" == */* && ( "$first" == *.* || "$first" == *:* || "$first" == localhost ) ]]; then
    echo "$ref"
  elif [[ "$ref" == */* ]]; then
    echo "docker.io/$ref"
  else
    echo "docker.io/library/$ref"
  fi
}

# pause-image 只准出現在 config.yaml 的頂層鍵；其他位置（config.yaml.d、systemd env／unit）中止交人工，
# 這支腳本只做「檔尾追加一行」，不猜 YAML 結構。
check_pause_image_locations() {
  local other
  other=$(grep -lE '^[[:space:]]*pause-image[[:space:]]*:|--pause-image' /etc/rancher/k3s/config.yaml.d/*.yaml /etc/systemd/system/k3s.service.env 2>/dev/null || true)
  [[ -z "$other" ]] || die "以下檔案也設定了 pause-image，請先人工處理：$other"
  if systemctl cat k3s 2>/dev/null | grep -qE -- '--pause-image'; then
    die "k3s systemd unit 的 ExecStart 帶了 --pause-image，請先人工處理"
  fi
  YAML_LINE=$(grep -nE '^pause-image[[:space:]]*:' "$CONFIG" || true)
  [[ $(grep -cE '^[[:space:]]*pause-image[[:space:]]*:' "$CONFIG" || true) == "$(grep -cE '^pause-image[[:space:]]*:' "$CONFIG" || true)" ]] \
    || die "$CONFIG 有縮排的 pause-image 行（非頂層鍵），請人工處理"
}

node_name() { k3s kubectl get nodes -o jsonpath='{.items[0].metadata.name}'; }

restart_and_wait() {
  say "重啟 k3s（$(date -Is)）"
  systemctl restart k3s
  # 只看 Ready 不夠：重啟在節點租約內完成時 Ready 從頭到尾都是舊的 True，要等新 kubelet 的 configz 回應。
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

# 該映像在 CRI 眼中的 pinned 狀態：印出 true／false／absent
image_pinned_state() {
  $CRICTL images -o json | python3 -c '
import json, sys
want = sys.argv[1]
for i in json.load(sys.stdin)["images"]:
    if want in i.get("repoTags", []):
        print("true" if i.get("pinned") else "false")
        break
else:
    print("absent")
' "$1"
}

verify() {
  local cur want state
  cur=$(current_sandbox)
  want=$(qualify "$cur")
  say "config.toml：pinned_images.sandbox = \"$cur\""
  [[ "$cur" == "$want" ]] || die "名稱不是完整形式（應為 $want），containerd 的字串比對對不上、映像不會被標成 pinned"
  state=$(image_pinned_state "$cur")
  say "映像 $cur 的 CRI pinned：$state"
  case "$state" in
    true)   say "✓ pinned，kubelet 的 image GC 會跳過它" ;;
    absent) say "⚠ 映像目前不在節點上；下一次有 pod 建 sandbox 時會以 pinned 標籤拉回，再跑一次 verify 確認" ;;
    *)      die "映像存在但 pinned=false（標籤未補上）" ;;
  esac
}

resolve_containerd_toml
[[ "$ACTION" == "rollback" ]] || check_pause_image_locations

case "$ACTION" in
  preflight)
    cur=$(current_sandbox); want=$(qualify "$cur")
    say "k3s：$(k3s --version | head -1)；啟動於 $(systemctl show k3s -p ActiveEnterTimestamp --value)"
    say "config.toml：$TOML"
    echo "pinned_images.sandbox = \"$cur\""
    echo "完整形式                = \"$want\""
    echo "config.yaml 的 pause-image：${YAML_LINE:-（無）}"
    echo "映像 CRI pinned：$(image_pinned_state "$cur")"
    if [[ "$cur" == "$want" ]]; then
      echo "✓ 名稱已是完整形式；apply 只會重新 pull 補標籤並驗收（不重啟）"
    else
      echo "→ apply 會在 $CONFIG 補 \`pause-image: $want\`、重啟 k3s、重新 pull 補 pinned 標籤"
    fi
    ;;
  apply)
    cur=$(current_sandbox); want=$(qualify "$cur")
    if [[ "$cur" != "$want" ]]; then
      TS=$(date +%Y%m%d-%H%M%S)
      mkdir -p "$BACKUP_ROOT/$TS"
      cp -a "$CONFIG" "$BACKUP_ROOT/$TS/config.yaml"
      say "已備份到 $BACKUP_ROOT/$TS"
      if [[ -n "$YAML_LINE" ]]; then
        # config.yaml 已有 pause-image 但 config.toml 還是短名：只能是值本身就是短名，改它
        die "$CONFIG 已有 pause-image（${YAML_LINE}）但不是完整形式，請人工改成 $want"
      fi
      tmp=$(mktemp)
      cat "$CONFIG" > "$tmp"
      [[ -z "$(tail -c1 "$tmp")" ]] || echo >> "$tmp"   # 補檔尾換行，避免黏在最後一行
      echo "pause-image: $want" >> "$tmp"
      python3 -c 'import yaml' 2>/dev/null \
        && { python3 -c 'import sys, yaml; yaml.safe_load(open(sys.argv[1]))' "$tmp" || { rm -f "$tmp"; die "追加後的 config.yaml 解析失敗，未改動"; }; }
      diff -u "$CONFIG" "$tmp" || true
      cat "$tmp" > "$CONFIG"   # 保留原檔權限與擁有者
      rm -f "$tmp"
      restart_and_wait
      resolve_containerd_toml
      cur=$(current_sandbox)
      [[ "$cur" == "$want" ]] || die "重啟後 config.toml 的 sandbox 仍是 \"$cur\"（預期 \"$want\"），請看 journalctl -u k3s"
    fi
    # 既有映像的標籤只有在 CRI 再次參照它時才會依設定補上；pull 是 CRI 原生的路徑，
    # 標籤補得上就同時證明了名稱比對已經對得上（不是直接用 ctr 硬塞標籤）。
    say "重新 pull $cur 以套用 pinned 標籤"
    $CRICTL pull "$cur"
    verify
    ;;
  verify)
    verify
    ;;
  rollback)
    TS="${2:-$(ls -1 "$BACKUP_ROOT" 2>/dev/null | sort | tail -1)}"
    [[ -n "$TS" && -f "$BACKUP_ROOT/$TS/config.yaml" ]] || die "找不到備份 $BACKUP_ROOT/$TS"
    cat "$BACKUP_ROOT/$TS/config.yaml" > "$CONFIG"
    say "已還原 $CONFIG（來源備份 $TS）；映像上已補的 pinned 標籤無害，不回退"
    restart_and_wait
    ;;
esac
