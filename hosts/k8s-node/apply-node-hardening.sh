#!/usr/bin/env bash
# 節點主機層硬化與 SSH 最佳化腳本
# 用於取代過去以特權 DaemonSet (node-sshd-optimizer / node-service-hardening)
# 在叢集內常駐滲透宿主機的反模式。
# 執行權限：root
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SSHD_CONF_SRC="$SCRIPT_DIR/sshd/99-performance.conf"
SSHD_CONF_DEST="/etc/ssh/sshd_config.d/99-performance.conf"

usage() {
  echo "Usage: sudo $0 {preflight|apply|verify}"
  exit 1
}

[ $# -ge 1 ] || usage
ACTION="$1"

check_root() {
  if [ "$(id -u)" -ne 0 ]; then
    echo "❌ 必須以 root 身分執行: sudo $0 $ACTION"
    exit 1
  fi
}

cmd_preflight() {
  echo "=== [Preflight] 檢查節點主機狀態 ==="
  if [ ! -f "$SSHD_CONF_SRC" ]; then
    echo "❌ 找不到來源 SSH 配置: $SSHD_CONF_SRC"
    exit 1
  fi
  echo "✔ 來源 SSH 設定檔存在: $SSHD_CONF_SRC"

  rpcbind_status="$(systemctl is-enabled rpcbind.socket 2>/dev/null || true)"
  echo "目前 rpcbind.socket 狀態: ${rpcbind_status:-not-found}"

  if [ -f "$SSHD_CONF_DEST" ]; then
    echo "目前 $SSHD_CONF_DEST 已存在。"
  else
    echo "目前 $SSHD_CONF_DEST 尚未配置。"
  fi
  echo "✔ Preflight 檢查完成。"
}

cmd_apply() {
  check_root
  echo "=== [Apply] 套用節點主機硬化與 SSH 最佳化 ==="

  # 1. 停用與屏蔽 rpcbind
  echo "--- 處理 rpcbind ---"
  if mount | grep -q " nfs\| nfs4"; then
    echo "⚠ 偵測到 NFS 掛載，保留 rpcbind 不處理。"
  else
    echo "Masking rpcbind.socket & rpcbind.service..."
    systemctl mask --now rpcbind.socket rpcbind.service 2>/dev/null || true
    echo "✔ rpcbind 已屏蔽。"
  fi

  # 2. 套用 SSH 最佳化配置
  echo "--- 套用 SSH 最佳化 ---"
  mkdir -p /etc/ssh/sshd_config.d
  cp "$SSHD_CONF_SRC" "$SSHD_CONF_DEST"
  chmod 644 "$SSHD_CONF_DEST"

  if sshd -t; then
    echo "✔ sshd 配置語法驗證通過，重載 sshd..."
    systemctl reload sshd || pkill -HUP -o sshd || true
    echo "✔ SSH 最佳化配置套用成功！"
  else
    echo "❌ ERROR: sshd 配置語法驗證失敗，立即回退..."
    rm -f "$SSHD_CONF_DEST"
    exit 1
  fi
}

cmd_verify() {
  echo "=== [Verify] 驗收硬化成果 ==="
  local ok=0

  # 驗證 rpcbind
  local rpc_state
  rpc_state="$(systemctl is-enabled rpcbind.socket 2>/dev/null || true)"
  if [ "$rpc_state" = "masked" ]; then
    echo "✅ rpcbind.socket: masked"
  else
    echo "⚠ rpcbind.socket 狀態為: $rpc_state (預期為 masked)"
    ok=1
  fi

  # 驗證 SSH config
  if [ -f "$SSHD_CONF_DEST" ] && cmp -s "$SSHD_CONF_SRC" "$SSHD_CONF_DEST"; then
    echo "✅ SSH 設定檔 $SSHD_CONF_DEST 內容與來源一致"
  else
    echo "❌ SSH 設定檔不存在或內容不符"
    ok=1
  fi

  if sshd -t 2>/dev/null; then
    echo "✅ sshd -t 語法檢查正常"
  else
    echo "❌ sshd 語法檢查失敗"
    ok=1
  fi

  return "$ok"
}

case "$ACTION" in
  preflight) cmd_preflight ;;
  apply) cmd_apply ;;
  verify) cmd_verify ;;
  *) usage ;;
esac
