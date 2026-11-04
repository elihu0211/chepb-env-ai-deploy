#!/usr/bin/env bash
# 冪等建立第一個 system_admin 帳號於指定的目標應用 realm。已存在時略過建立，
# 不覆寫既有密碼。取代 handbook「第一個管理員帳號（手動建立）」的手動點擊步驟。
#
# Usage: bash scripts/keycloak-bootstrap/ensure-system-admin.sh --realm <chepb|chepb-staging> --username <name>
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
# shellcheck source=./lib.sh
source ./lib.sh

TARGET_REALM=""
USERNAME=""
while [ $# -gt 0 ]; do
  case "$1" in
    --realm) TARGET_REALM="$2"; shift 2 ;;
    --username) USERNAME="$2"; shift 2 ;;
    *) echo "ERROR: unknown argument '$1'" >&2; exit 1 ;;
  esac
done
if [ -z "$USERNAME" ]; then
  echo "ERROR: --username <name> is required" >&2
  exit 1
fi
require_realm_and_login "$TARGET_REALM"

EXISTING_ID=$(kcadm_exec get users -r "$TARGET_REALM" -q username="$USERNAME" --fields id 2>/dev/null \
  | grep '"id"' | head -1 | sed 's/.*: *"\(.*\)".*/\1/' || true)

if [ -n "$EXISTING_ID" ]; then
  echo "帳號 '$USERNAME' 已存在於 realm '$TARGET_REALM'（id=$EXISTING_ID）— 略過建立，不覆寫既有密碼"
  exit 0
fi

echo "在 realm '$TARGET_REALM' 建立帳號 '$USERNAME'..."
TEMP_PASSWORD=$(openssl rand -base64 24)

USER_JSON=$(cat <<EOF
{
  "username": "$USERNAME",
  "enabled": true,
  "requiredActions": ["UPDATE_PASSWORD", "CONFIGURE_TOTP"]
}
EOF
)
NEW_ID=$(kcadm_exec create users -r "$TARGET_REALM" -b "$USER_JSON" -i)

kcadm_exec set-password -r "$TARGET_REALM" --userid "$NEW_ID" --new-password "$TEMP_PASSWORD" --temporary
kcadm_exec add-roles -r "$TARGET_REALM" --uusername "$USERNAME" --rolename system_admin

echo "✓ 帳號 '$USERNAME' 已建立（id=$NEW_ID），已指派 system_admin 角色、UPDATE_PASSWORD/CONFIGURE_TOTP required actions"
echo ""
echo "臨時密碼（僅顯示這一次，請立即離線記錄，勿貼入任何聊天工具或票證系統）："
echo "  $TEMP_PASSWORD"
