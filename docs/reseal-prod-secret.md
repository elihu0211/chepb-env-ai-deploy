---
type: how-to
applies-to: prod
---

# 更新 prod 的應用機密

`apps/overlays/prod/sealed-secrets/.env.prod.enc`（SOPS 加密）是 `chepb-app-secret`、`litellm-api-key-secret` 的來源。它在 `main` 變更時，CI 的 `reseal-prod-secret` 以 prod 的 sealed-secrets 公鑰憑證重新封裝，commit 回 `main`。prod 追 `prod/v*` tag，新的 SealedSecret 在下一次發版才上線（[release-prod.md](release-prod.md)）。

## 前提：CI 變數（一次性）

| 變數 | 型別 | 內容 |
|------|------|------|
| `SOPS_AGE_KEY` | Variable，protected、masked | age 私鑰全文（與 staging 同一把，`.sops.yaml` 只有一個 recipient） |
| `SEALED_SECRETS_CERT_PROD` | File，protected，不 mask | prod sealed-secrets controller 的公鑰憑證（不是機密） |

CI 連不到 prod 叢集（TWCC），所以憑證由變數提供。取得憑證：

```bash
kubeseal --fetch-cert --context twcc-prod --controller-namespace sealed-secrets > ./sealed-secrets-prod.pem
```

GitLab → `thuaisse-lab/chepb-deploy` → Settings → CI/CD → Variables → Add variable：Type 選 File、Key `SEALED_SECRETS_CERT_PROD`、Value 貼上檔案內容、勾 Protect variable。之後刪除本機檔。

controller 每 30 天換新金鑰並保留舊的，用較舊的憑證封裝仍解得開；換新憑證不是必要步驟。

## 更新機密

1. 編輯來源檔：`sops apps/overlays/prod/sealed-secrets/.env.prod.enc`
2. 開 MR 合併進 `main`。
3. `main` pipeline 的 `reseal-prod-secret` 會 commit `ci: reseal prod chepb-app-secret from SOPS source`。這個 commit 由 job token 推送、不會有自己的 pipeline。
4. 發版：在包含該 commit 的 `main` pipeline（之後任何一條，例如下一個 Image Updater commit 的）按 `release-prod`；映像沒變時就是只發清單變更。
5. 確認 Secret 已更新：

   ```bash
   kubectl --context twcc-prod -n chepb get sealedsecret chepb-app-secret \
     -o jsonpath='{.status.conditions[?(@.type=="Synced")].status}{"\n"}'
   ```

本機重新封裝（不經 CI）：`bash scripts/ops/reseal-secrets.sh prod`，會以 `twcc-prod` context 現取憑證。
