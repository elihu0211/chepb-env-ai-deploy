#!/usr/bin/env bash
# 冪等建立/驗證後端 Admin API 用的 confidential client（Service Account + realm-management
# 角色：manage-users / view-users / view-realm）於指定的目標應用 realm。clientId 依環境
# 而異（chepb → chepb-admin；chepb-staging → chepb-staging-admin，見 lib.sh resolve_client_id）。
# 正常流程由 config-cli 依 realm 匯入檔建立這個 client（見同目錄 README.md）；本腳本供手動補建。
#
# Usage: bash scripts/keycloak-bootstrap/ensure-admin-client.sh --realm <chepb|chepb-staging>
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
# shellcheck source=./lib.sh
source ./lib.sh

TARGET_REALM=""
while [ $# -gt 0 ]; do
  case "$1" in
    --realm) TARGET_REALM="$2"; shift 2 ;;
    *) echo "ERROR: unknown argument '$1'" >&2; exit 1 ;;
  esac
done
require_realm_and_login "$TARGET_REALM"
CLIENT_ID="$(resolve_client_id "$TARGET_REALM")"

EXISTING_ID=$(kcadm_exec get clients -r "$TARGET_REALM" -q clientId="$CLIENT_ID" --fields id 2>/dev/null \
  | grep '"id"' | head -1 | sed 's/.*: *"\(.*\)".*/\1/' || true)

if [ -n "$EXISTING_ID" ]; then
  echo "$CLIENT_ID client 已存在於 realm '$TARGET_REALM'（id=$EXISTING_ID）— 僅驗證設定"
  # grep -E（非 sed \|）：BSD sed（macOS 預設）不支援 BRE 內的 \| 交替語法，會靜默不轉換。
  SA_ENABLED=$(kcadm_exec get "clients/$EXISTING_ID" -r "$TARGET_REALM" --fields serviceAccountsEnabled \
    | grep -Eo 'true|false')
  if [ "$SA_ENABLED" != "true" ]; then
    echo "WARNING: $CLIENT_ID client 存在但 serviceAccountsEnabled=false，需人工修正" >&2
    exit 1
  fi
  echo "✓ $CLIENT_ID client 驗證通過（Service Accounts 已啟用）"
  exit 0
fi

echo "在 realm '$TARGET_REALM' 建立 $CLIENT_ID client..."
CLIENT_JSON=$(cat <<EOF
{
  "clientId": "$CLIENT_ID",
  "enabled": true,
  "publicClient": false,
  "serviceAccountsEnabled": true,
  "standardFlowEnabled": false,
  "directAccessGrantsEnabled": false,
  "implicitFlowEnabled": false
}
EOF
)
NEW_ID=$(kcadm_exec create clients -r "$TARGET_REALM" -b "$CLIENT_JSON" -i)

for ROLE in manage-users view-users view-realm; do
  kcadm_exec add-roles -r "$TARGET_REALM" \
    --uusername "service-account-$CLIENT_ID" \
    --cclientid realm-management \
    --rolename "$ROLE"
done

echo "✓ $CLIENT_ID client 已建立（id=$NEW_ID），已指派 realm-management 角色：manage-users, view-users, view-realm"
echo "後續：不必複製 client secret；下一次 Argo CD 同步會以 SealedSecret 的 KEYCLOAK_ADMIN_CLIENT_SECRET 覆寫（見 scripts/keycloak-bootstrap/README.md）"
