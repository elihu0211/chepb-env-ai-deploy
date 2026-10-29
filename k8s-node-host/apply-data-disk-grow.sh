#!/usr/bin/env bash
# 在 k3s 節點**本機**安裝「雲端擴盤後自動把檔案系統擴到整顆」（用 root 執行）。脈絡見同層 README。
#
#   sudo bash apply-data-disk-grow.sh preflight   # 唯讀：列出每個 ext4／xfs 掛載的裝置與檔案系統大小
#   sudo bash apply-data-disk-grow.sh apply       # 放檔 → reload → 啟用 timer → 立即跑一次
#   sudo bash apply-data-disk-grow.sh verify      # 唯讀：檢查檔案、timer、udev 規則、最近一次執行
#   sudo bash apply-data-disk-grow.sh remove      # 停用並移除（不動任何檔案系統）
#
# 不重啟 k3s、不碰 pod、不改 fstab；唯一會寫的是 chepb-grow-fs 在「裝置比檔案系統大」時的線上擴充。
set -euo pipefail

ACTION="${1:-}"
HERE="$(cd "$(dirname "$0")" && pwd)/data-disk"
SBIN=/usr/local/sbin/chepb-grow-fs
UNIT_DIR=/etc/systemd/system
RULE=/etc/udev/rules.d/99-chepb-grow-fs.rules

die() { echo "✗ $*" >&2; exit 1; }
say() { echo "── $*"; }

[[ $EUID -eq 0 ]] || die "請用 root 執行（sudo bash $0 ...）"
for f in chepb-grow-fs chepb-grow-fs.service chepb-grow-fs.timer 99-chepb-grow-fs.rules; do
  [[ -f "$HERE/$f" ]] || die "找不到 $HERE/$f"
done

need_tools() {
  local t
  for t in findmnt blockdev flock tune2fs; do command -v "$t" >/dev/null || die "缺少 $t"; done
  # xfs_info／xfs_growfs 只有主機真的有 xfs 掛載時才必要
  if findmnt -rn -t xfs -o SOURCE | grep -q '^/dev/'; then
    command -v xfs_growfs >/dev/null || die "有 xfs 掛載但缺少 xfs_growfs（apt install xfsprogs）"
  fi
  command -v resize2fs >/dev/null || die "缺少 resize2fs（apt install e2fsprogs）"
}

case "$ACTION" in
  preflight)
    need_tools
    say "目前狀態（--check，不會擴任何東西）"
    bash "$HERE/chepb-grow-fs" --check
    ;;
  apply)
    need_tools
    say "放檔"
    install -m 0755 "$HERE/chepb-grow-fs" "$SBIN"
    install -m 0644 "$HERE/chepb-grow-fs.service" "$UNIT_DIR/chepb-grow-fs.service"
    install -m 0644 "$HERE/chepb-grow-fs.timer" "$UNIT_DIR/chepb-grow-fs.timer"
    install -m 0644 "$HERE/99-chepb-grow-fs.rules" "$RULE"
    say "reload"
    systemctl daemon-reload
    udevadm control --reload
    systemctl enable --now chepb-grow-fs.timer
    say "立即跑一次"
    systemctl start chepb-grow-fs.service
    journalctl -u chepb-grow-fs.service -n 20 --no-pager -o cat
    ;;
  verify)
    [[ -x "$SBIN" ]] || die "$SBIN 不存在或不可執行"
    cmp -s "$HERE/chepb-grow-fs" "$SBIN" || die "$SBIN 與 repo 內容不同"
    cmp -s "$HERE/99-chepb-grow-fs.rules" "$RULE" || die "$RULE 與 repo 內容不同"
    systemctl is-enabled --quiet chepb-grow-fs.timer || die "timer 未啟用"
    systemctl is-active --quiet chepb-grow-fs.timer || die "timer 未執行"
    udevadm verify "$RULE" >/dev/null 2>&1 || echo "⚠ udevadm verify 不接受該規則（舊版 udev 無此子命令時可忽略）"
    say "下次觸發"; systemctl list-timers chepb-grow-fs.timer --no-pager
    say "最近一次執行"; journalctl -u chepb-grow-fs.service -n 10 --no-pager -o cat
    echo "✓ 已安裝"
    ;;
  remove)
    systemctl disable --now chepb-grow-fs.timer 2>/dev/null || true
    rm -f "$UNIT_DIR/chepb-grow-fs.service" "$UNIT_DIR/chepb-grow-fs.timer" "$RULE" "$SBIN"
    systemctl daemon-reload
    udevadm control --reload
    echo "✓ 已移除（檔案系統維持現狀）"
    ;;
  *) die "用法：$0 preflight|apply|verify|remove" ;;
esac
