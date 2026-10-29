#!/usr/bin/env bash
# 在節點上安裝 containernetworking/plugins 的 portmap 二進制檔至 /opt/cni/bin/
# 用於支援 Cilium CNI chaining (cni.chainingMode: portmap) 與 hostPort。
# 取代原先在叢集內常駐的 cni-portmap-installer DaemonSet。
# 執行權限：root
set -euo pipefail

CNI_BIN_DIR="/opt/cni/bin"
PORTMAP_BIN="$CNI_BIN_DIR/portmap"
PLUGINS_VERSION="v1.9.1"
EXPECTED_SHA256="b98f74a0f8522f0a83867178729c1aa70f2158f90c45a2ca8fa791db1c76b303"
TARBALL_URL="https://github.com/containernetworking/plugins/releases/download/${PLUGINS_VERSION}/cni-plugins-linux-amd64-${PLUGINS_VERSION}.tgz"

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
  echo "=== [Preflight] 檢查 portmap plugin 狀態 ==="
  if [ -x "$PORTMAP_BIN" ]; then
    echo "✔ 目前 $PORTMAP_BIN 已安裝: $($PORTMAP_BIN 2>&1 || true)"
  else
    echo "⚠ $PORTMAP_BIN 尚未安裝或不具可執行權限。"
  fi
}

cmd_apply() {
  check_root
  echo "=== [Apply] 安裝 CNI portmap plugin (${PLUGINS_VERSION}) ==="

  mkdir -p "$CNI_BIN_DIR"
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "$TMP_DIR"' EXIT

  echo "下載 CNI plugins tarball..."
  curl -fsSL -o "$TMP_DIR/cni-plugins.tgz" "$TARBALL_URL"

  echo "校驗 sha256 雜湊值..."
  echo "${EXPECTED_SHA256}  $TMP_DIR/cni-plugins.tgz" | sha256sum -c -

  echo "解壓 ./portmap..."
  tar -xzf "$TMP_DIR/cni-plugins.tgz" -C "$TMP_DIR" ./portmap
  install -m 0755 "$TMP_DIR/portmap" "$PORTMAP_BIN"

  echo "✔ portmap 已成功安裝至 $PORTMAP_BIN"
  cmd_verify
}

cmd_verify() {
  echo "=== [Verify] 驗收 portmap 安裝狀態 ==="
  if [ -x "$PORTMAP_BIN" ]; then
    echo "✅ $PORTMAP_BIN 正常可執行: $($PORTMAP_BIN 2>&1 || true)"
    return 0
  else
    echo "❌ $PORTMAP_BIN 不存在或不可執行！"
    return 1
  fi
}

case "$ACTION" in
  preflight) cmd_preflight ;;
  apply) cmd_apply ;;
  verify) cmd_verify ;;
  *) usage ;;
esac
