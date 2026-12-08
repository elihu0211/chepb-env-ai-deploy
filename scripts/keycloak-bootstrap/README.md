# Keycloak 管理 client 與首位管理員

給建置新 realm 的維運者：冪等建立後端呼叫 Admin API 用的 client，以及第一個 `system_admin` 帳號。需要目標叢集的 `kubectl` context，且 `chepb-keycloak` StatefulSet 已在執行。

[← chepb-deploy](../../README.md)

```mermaid
---
config:
  look: neo
---
flowchart LR
    a["ensure-admin-client.sh"] --> b["複製 client secret"] --> c["寫入 .env.&lt;env&gt;.enc"] --> d["reseal-secrets.sh 與 PR"]
    a --> e["ensure-system-admin.sh"]
```

## 認證模型

腳本在 pod 內讀取 `KC_BOOTSTRAP_ADMIN_USERNAME`、`KC_BOOTSTRAP_ADMIN_PASSWORD` 登入 `master` realm，只作為登入來源；所有變更都在 `--realm` 指定的 realm。

## 對照

| `--realm` | namespace | context | clientId |
|-----------|-----------|---------|----------|
| `chepb` | `chepb` | `twcc-prod` | `chepb-admin` |
| `chepb-staging` | `chepb-staging` | `envcite-staging` | `chepb-staging-admin` |

對照寫死在 [`lib.sh`](lib.sh)；本機 staging context 名稱不同時，需先改名或修改該檔。

## 腳本

| 腳本 | 作用 | 已存在時 |
|------|------|----------|
| `ensure-admin-client.sh` | 建立 confidential client，指派 `realm-management` 的 `manage-users`、`view-users`、`view-realm` | 只驗證 service account 已啟用 |
| `ensure-system-admin.sh` | 建立 `system_admin`，要求改密碼與設定 TOTP | 略過，不重設密碼 |
| `lib.sh` | 共用函式，不直接執行 | — |

```bash
bash scripts/keycloak-bootstrap/ensure-admin-client.sh --realm <realm>
```

```bash
bash scripts/keycloak-bootstrap/ensure-system-admin.sh --realm <realm> --username <帳號名稱>
```

## 注入 client secret

腳本不取出 secret，需手動處理：

1. Admin Console → 目標 realm → Clients → 該 client → Credentials，複製 Client secret。
2. 寫入加密來源檔的 `KEYCLOAK_ADMIN_CLIENT_SECRET`：

   ```bash
   sops apps/overlays/<env>/sealed-secrets/.env.<env>.enc
   ```

3. 依 [reseal-prod-secret.md](../../docs/reseal-prod-secret.md) 重新封裝並提交。

臨時密碼只顯示一次：離線交給使用者，不貼到聊天工具、票證系統或任何會留紀錄的地方。
