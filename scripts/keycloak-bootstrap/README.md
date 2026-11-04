# Keycloak realm admin bootstrap

冪等腳本，用於建立後端呼叫 Keycloak Admin API 所需的 client 與第一個 `system_admin` 帳號，取代在 Admin Console 手動操作。

[← chepb-deploy](../../README.md)

## 認證模型

腳本以 Keycloak `master` realm 內建的 superadmin 登入取得管理權限。該帳密（`KC_BOOTSTRAP_ADMIN_USERNAME`／`KC_BOOTSTRAP_ADMIN_PASSWORD`）已由 `chepb-keycloak` StatefulSet 注入 pod 環境變數，腳本直接在 pod 內讀取，不需另外取得 secret。

`master` realm 只作為登入來源，腳本不會在其中建立或修改任何資源；所有操作都對 `--realm` 指定的目標 realm 進行。

## 腳本

| 腳本 | 用途 |
|------|------|
| `lib.sh` | 共用函式（`kcadm_exec`、登入、clientId／namespace 對映、cleanup trap），由下列腳本 source，不直接執行 |
| `ensure-admin-client.sh` | 建立或驗證後端 Admin API 使用的 confidential client，並指派 `realm-management` 角色（`manage-users`、`view-users`、`view-realm`） |
| `ensure-system-admin.sh` | 建立第一個 `system_admin` 帳號，並設定 `UPDATE_PASSWORD`、`CONFIGURE_TOTP` required actions |

`--realm` 的合法值，以及各 realm 對應的 namespace 與 clientId，定義於 `lib.sh`；不同環境的 clientId 不同，不可混用，腳本依 `--realm` 自動選擇。其餘輸入會直接報錯終止。

## 使用

```bash
bash scripts/keycloak-bootstrap/ensure-admin-client.sh --realm <realm>
bash scripts/keycloak-bootstrap/ensure-system-admin.sh --realm <realm> --username <帳號名稱>
```

前置條件：本機已設定 `kubectl` 且有目標叢集的 context（腳本依 `--realm` 選用），對應 namespace 的 `chepb-keycloak` StatefulSet 已在執行。

## 冪等行為

- `ensure-admin-client.sh`：client 已存在時只驗證 `serviceAccountsEnabled=true`，不重複建立；不存在時才建立並指派角色。
- `ensure-system-admin.sh`：同名帳號已存在時回報「已存在，略過建立」，**不會**重設或覆寫既有密碼；不存在時才建立，並在 stdout 印出一次性臨時密碼。

兩支腳本可重複執行，對已存在的資源是安全的 no-op。

## 建立後：取得並注入 client secret

`ensure-admin-client.sh` 只建立 client，**不會**取得或注入 client secret——secret 屬一次性機密，須手動處理：

1. **取得**：Keycloak Admin Console → 目標 realm → `Clients` → 對應的 client → `Credentials` 分頁 → 複製 `Client secret`。
2. **注入**：寫進該環境的 SOPS 加密環境檔（人唯一該編輯的地方），key 為 `KEYCLOAK_ADMIN_CLIENT_SECRET`：

   ```bash
   sops apps/overlays/<env>/sealed-secrets/.env.<env>.enc
   ```

3. **重新封裝**：

   ```bash
   bash scripts/ops/reseal-secrets.sh <env>    # 無參數則處理全部環境
   ```

   會由加密環境檔重新產出 `overlays/<env>/sealed-secrets/chepb-app-secret.yaml`；提交後由 Argo CD 套用。

`ensure-system-admin.sh` 印出的臨時密碼僅顯示一次，請立即離線記錄並交接給該帳號的使用者，不要貼入聊天工具、票證系統或任何會被記錄的地方。
