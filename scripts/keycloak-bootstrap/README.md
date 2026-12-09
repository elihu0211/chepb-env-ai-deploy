# Keycloak 管理 client 與首位管理員

給建置新 realm 的維運者：後端呼叫 Admin API 用的 client 由清單宣告，本目錄的腳本建立第一個 `system_admin` 帳號。需要目標叢集的 `kubectl` context，且 `chepb-keycloak` StatefulSet 已在執行。

[← chepb-env-ai-deploy](../../README.md)

```mermaid
---
config:
  look: neo
---
flowchart LR
    a["寫入 .env.&lt;env&gt;.enc"] --> b["reseal-secrets.sh 與 PR"] --> c["Argo CD 同步"] --> d["config-cli 匯入 realm 與 client"] --> e["ensure-system-admin.sh"]
```

## 後端 admin client

| 項目 | 來源 |
|------|------|
| client 與 `realm-management` 角色 | [`chepb-realm-export.json`](../../apps/base/keycloak/chepb-realm-export.json)，由 PostSync Job `chepb-keycloak-config-cli` 匯入 |
| client secret | `chepb-app-secret` 的 `KEYCLOAK_ADMIN_CLIENT_SECRET`；每次同步以它覆寫 Keycloak 內的值 |
| `kc-admin-api` scope（[D27](../../docs/decisions.md)） | PostSync Job `chepb-keycloak-seed-config-cli-client` |

換 client secret：改加密來源檔的 `KEYCLOAK_ADMIN_CLIENT_SECRET`，依 [reseal-prod-secret.md](../../docs/reseal-prod-secret.md) 重新封裝並提交。不在 Admin Console 改，下一次同步會蓋回。

```bash
sops apps/overlays/<env>/sealed-secrets/.env.<env>.enc
```

新 realm 的第一次同步：scope Job 排在 config-cli 之前，client 剛建立時還沒有 `kc-admin-api`，要再同步一次才補上；補上前後端的帳號管理回 `IDP_AUTH_FAILED`。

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
| `ensure-admin-client.sh` | 手動補建 admin client 與角色；正常流程由 config-cli 建立，不需要 | 只驗證 service account 已啟用 |
| `ensure-system-admin.sh` | 建立 `system_admin`，要求改密碼與設定 TOTP | 略過，不重設密碼 |
| `lib.sh` | 共用函式，不直接執行 | — |

```bash
bash scripts/keycloak-bootstrap/ensure-admin-client.sh --realm <realm>
```

```bash
bash scripts/keycloak-bootstrap/ensure-system-admin.sh --realm <realm> --username <帳號名稱>
```

臨時密碼只顯示一次：離線交給使用者，不貼到聊天工具、票證系統或任何會留紀錄的地方。
