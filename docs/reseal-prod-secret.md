---
type: how-to
applies-to: staging, prod
---

# 更新應用機密並重新封裝（本機）

`apps/overlays/<env>/sealed-secrets/.env.<env>.enc`（SOPS 加密）是 `chepb-app-secret`、`litellm-api-key-secret` 的來源。人只編輯加密來源，再**在本機**重新封裝成 SealedSecret、一起提交；CI 不碰 age 私鑰，也不封裝（[decisions.md](decisions.md) D22）。staging 追 `main`，合併即同步；prod 追 `prod/v*` tag，新的 SealedSecret 在下一次晉升才上線（[promote-prod.md](promote-prod.md)）。

## 前提

| 項目 | 說明 |
|------|------|
| 工具 | `sops`、`age`、`kubeseal`、`kubectl`、`curl` |
| age 私鑰 | `~/.config/sops/age/chepb-secrets.txt`（兩區同一把，`.sops.yaml` 只有一個 recipient）；要放別處就設 `SOPS_AGE_KEY_FILE` |
| staging 憑證 | 腳本從公開 URL 取 sealed-secrets 的公鑰憑證，不需要 kube context |
| prod 憑證 | 腳本以 `kubeseal --fetch-cert --context twcc-prod` 現取，需要 `twcc-prod` context（管理連線走 Tailscale） |

公鑰憑證不是機密。controller 每 30 天換新金鑰並保留舊的，用較舊的憑證封裝仍解得開。

## 更新機密

1. 開分支與 worktree（`main` 不直接改）。
2. 編輯來源檔：`sops apps/overlays/<env>/sealed-secrets/.env.<env>.enc`。
3. 重新封裝：`bash scripts/ops/reseal-secrets.sh <env>`（不帶參數＝兩區都封）。某個環境取不到憑證時，那個環境明確失敗、不動它的輸出檔，不會拿別區的憑證頂替。
4. 檢查 `git diff --stat`：應該只有 `.env.<env>.enc`、`chepb-app-secret.yaml`、`litellm-api-key-secret.yaml`。**來源與封裝結果要在同一個 PR**：沒有任何守門會比對兩者是否一致（`check-sealedsecret-encrypteddata.py` 只驗密文格式），只改了 `.enc` 而沒重封，叢集就一直是舊值。
5. 開 PR，`ci-ok` 綠燈後合併。staging 隨 `main` 同步；prod 在下一次 `promote-prod` 上線（映像沒變時就是只發清單變更）。
6. 確認 Secret 已更新：

   ```bash
   kubectl --context twcc-prod -n chepb get sealedsecret chepb-app-secret \
     -o jsonpath='{.status.conditions[?(@.type=="Synced")].status}{"\n"}'
   ```
