---
type: how-to
applies-to: prod
---

# 更新 prod 的應用機密

`apps/overlays/prod/sealed-secrets/.env.prod.enc`（SOPS 加密）是 `chepb-app-secret`、`litellm-api-key-secret` 的來源。它在 `main` 變更時，`reseal-secrets` workflow 以 prod 的 sealed-secrets 公鑰憑證重新封裝，以 CI App 的身分 commit 回 `main`。prod 追 `prod/v*` tag，新的 SealedSecret 在下一次晉升才上線（[promote-prod.md](promote-prod.md)）。

## 前提：secrets（一次性）

倉庫 Settings → Secrets and variables → Actions → Repository secrets（完整清單與 CI App 見 [github-settings.md](github-settings.md)）：

| secret | 內容 |
|--------|------|
| `SOPS_AGE_KEY` | age 私鑰全文（與 staging 同一把，`.sops.yaml` 只有一個 recipient） |
| `SEALED_SECRETS_CERT_PROD` | prod sealed-secrets controller 的公鑰憑證（不是機密） |
| `CI_APP_ID`、`CI_APP_PRIVATE_KEY` | CI App（寫回 `main` 用；App 權杖推的 commit 才會觸發 `ci`） |

CI 連不到 prod 叢集（TWCC），所以憑證由 secret 提供。取得憑證並設定：

```bash
kubeseal --fetch-cert --context twcc-prod --controller-namespace sealed-secrets > ./sealed-secrets-prod.pem
gh secret set SEALED_SECRETS_CERT_PROD < ./sealed-secrets-prod.pem
rm -f ./sealed-secrets-prod.pem
```

controller 每 30 天換新金鑰並保留舊的，用較舊的憑證封裝仍解得開；換新憑證不是必要步驟。

## 更新機密

1. 編輯來源檔：`sops apps/overlays/prod/sealed-secrets/.env.prod.enc`
2. 開 PR 合併進 `main`。
3. `reseal-secrets` workflow 判定來源檔比封裝結果新，會 commit `ci: reseal prod chepb-app-secret from SOPS source`。這個 commit 由 CI App 推送，所以會觸發 `ci`；workflow 的路徑條件只看 `.env.*.enc`，不會因此再跑一次。
4. 晉升：在包含該 commit 的 `main` 執行 `promote-prod`；映像沒變時就是只發清單變更。
5. 確認 Secret 已更新：

   ```bash
   kubectl --context twcc-prod -n chepb get sealedsecret chepb-app-secret \
     -o jsonpath='{.status.conditions[?(@.type=="Synced")].status}{"\n"}'
   ```

本機重新封裝（不經 CI）：`bash scripts/ops/reseal-secrets.sh prod`，會以 `twcc-prod` context 現取憑證。`reseal-secrets` 漏跑時（例如 App 權杖過期），修好後在 Actions 手動執行它即可補封。
