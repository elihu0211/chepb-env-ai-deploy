#!/usr/bin/env bash
# 共用函式：對 chepb-keycloak pod 執行 kcadm.sh，取代手動點擊 KC Admin Console。
# 用 master realm 內建 superadmin（KC_BOOTSTRAP_ADMIN_USERNAME/_PASSWORD，pod 內既有
# 環境變數，對應 chepb-infra-secret 的 KC_ADMIN/KC_ADMIN_PASSWORD）登入，僅作為認證
# 來源；所有後續操作一律對 --realm 指定的目標應用 realm 下手，不在 master realm 建立任何資源。
# 由 ensure-admin-client.sh / ensure-system-admin.sh source 使用，不直接執行。
set -euo pipefail

# 明確指定 kubectl --context：本機 ambient context 常停在無關叢集（如 labserver），
# 不指定會靜默打到錯的 cluster 或報 namespace not found。chepb-staging 在 staging-server
# （本機 context 名稱固定叫 default）；chepb（prod）自 TWCC 遷移後改叫 twcc-prod——
# 兩者是不同實體叢集，不可共用同一個 context 名稱硬編碼。
KCADM_BIN="/opt/keycloak/bin/kcadm.sh"
KCADM_CONFIG="/tmp/kcadm-bootstrap-$$.config"
NAMESPACE=""
KCTX=""

resolve_namespace() {
  case "$1" in
    chepb) echo "chepb" ;;
    chepb-staging) echo "chepb-staging" ;;
    *)
      echo "ERROR: unknown --realm '$1', expected 'chepb' or 'chepb-staging'" >&2
      exit 1
      ;;
  esac
}

resolve_context() {
  case "$1" in
    chepb) echo "twcc-prod" ;;
    chepb-staging) echo "default" ;;
    *)
      echo "ERROR: unknown --realm '$1', expected 'chepb' or 'chepb-staging'" >&2
      exit 1
      ;;
  esac
}

# chepb-admin 這個 clientId 因環境而異：base 預設 chepb-admin 在 chepb-staging realm
# 不存在（見 infra/k8s/apps/overlays/staging/patches/backend-deployment.yaml 的註解），
# staging 後端已 override 成 chepb-staging-admin；不可對兩環境都寫死同一個 clientId。
resolve_client_id() {
  case "$1" in
    chepb) echo "chepb-admin" ;;
    chepb-staging) echo "chepb-staging-admin" ;;
    *)
      echo "ERROR: unknown --realm '$1', expected 'chepb' or 'chepb-staging'" >&2
      exit 1
      ;;
  esac
}

# 供 trap 使用：清除 pod 內殘留的 kcadm config（含 token），確保憑證不落地殘留
cleanup_kcadm_config() {
  kubectl --context "$KCTX" exec -n "$NAMESPACE" statefulset/chepb-keycloak -- rm -f "$KCADM_CONFIG" >/dev/null 2>&1 || true
}

kcadm_login() {
  # shellcheck disable=SC2016 # 單引號區塊刻意不在本機展開：$KC_BOOTSTRAP_ADMIN_*、$KC_HTTP_PORT
  # 要由 pod 內的 remote shell 讀取自己的環境變數（staging 實際為 8080、prod 為 8180，
  # 兩環境不同，故不可寫死 port，一律讀 pod 自己的 KC_HTTP_PORT）；只有 $KCADM_BIN/
  # $KCADM_CONFIG 需要本機值，已用 '"$VAR"' 明確串接展開。
  kubectl --context "$KCTX" exec -n "$NAMESPACE" statefulset/chepb-keycloak -- sh -c '
    if [ -z "${KC_BOOTSTRAP_ADMIN_USERNAME:-}" ] || [ -z "${KC_BOOTSTRAP_ADMIN_PASSWORD:-}" ]; then
      echo "ERROR: KC_BOOTSTRAP_ADMIN_USERNAME/KC_BOOTSTRAP_ADMIN_PASSWORD not set in keycloak pod env" >&2
      exit 1
    fi
    if [ -z "${KC_HTTP_PORT:-}" ]; then
      echo "ERROR: KC_HTTP_PORT not set in keycloak pod env" >&2
      exit 1
    fi
    '"$KCADM_BIN"' config credentials \
      --server "http://localhost:${KC_HTTP_PORT}" --realm master --client admin-cli \
      --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" \
      --config '"$KCADM_CONFIG"'
  '
}

kcadm_exec() {
  kubectl --context "$KCTX" exec -n "$NAMESPACE" statefulset/chepb-keycloak -- \
    "$KCADM_BIN" "$@" --config "$KCADM_CONFIG"
}

# 供各腳本共用：解析 --realm，設定 NAMESPACE，掛 cleanup trap，並登入 master realm。
# 呼叫後其餘 CLI 參數留在 "$@"（caller 需自行再解析）。
require_realm_and_login() {
  TARGET_REALM="$1"
  if [ -z "$TARGET_REALM" ]; then
    echo "ERROR: --realm <chepb|chepb-staging> is required" >&2
    exit 1
  fi
  NAMESPACE="$(resolve_namespace "$TARGET_REALM")"
  KCTX="$(resolve_context "$TARGET_REALM")"
  trap cleanup_kcadm_config EXIT
  kcadm_login
}
