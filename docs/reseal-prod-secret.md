---
type: how-to
applies-to: staging, prod
---

# 更新應用機密並重新封裝

給要修改 `chepb-app-secret`、`litellm-api-key-secret` 的維運者。兩者的唯一編輯點是 `apps/overlays/<env>/sealed-secrets/.env.<env>.enc`（SOPS 加密）；CI 不持有 age 私鑰、不封裝（[D22](decisions.md)）。

**staging 與 prod 目前都停用本流程。** `.env.*.enc` 落後叢集現值（staging 自 2026-12-15、prod 自 2026-12-16 起，多個值直接在 SealedSecret 換新），`reseal-secrets.sh` 會拒絕兩區；重建加密來源前不要用它改值。

[← 文件索引](README.md)

```mermaid
---
config:
  look: neo
---
flowchart LR
    edit["sops 編輯 .env.&lt;env&gt;.enc"] --> seal["reseal-secrets.sh"]
    seal --> a["chepb-app-secret.yaml"]
    seal -->|"只含 LLM_API_KEY"| l["litellm-api-key-secret.yaml"]
    a --> pr["同一個 PR"]
    l --> pr
    pr --> s["staging：合併即同步"]
    pr --> p["prod：下一次晉升"]
```

## 前提

| 項目 | 需求 |
|------|------|
| 工具 | `sops`、`age`、`kubeseal`、`kubectl`、`curl` |
| age 私鑰 | `~/.config/sops/age/chepb-secrets.txt`，或以 `SOPS_AGE_KEY_FILE` 指定 |
| staging 公鑰憑證 | 腳本從公開 URL 取得 |
| prod 公鑰憑證 | 腳本經 `twcc-prod` context 現取（管理網路） |

公鑰憑證不是機密；controller 換發金鑰時保留舊金鑰，既有密文仍可解。

## 步驟

1. 建分支。
2. 編輯來源：

   ```bash
   sops apps/overlays/<env>/sealed-secrets/.env.<env>.enc
   ```

3. 重新封裝（不帶參數＝兩區）：

   ```bash
   bash scripts/ops/reseal-secrets.sh <env>
   ```

4. 檢查 diff：

   ```bash
   git diff --stat
   ```

   應只有 `.env.<env>.enc` 與兩個 SealedSecret。

5. 開 PR，`ci-ok` 通過後合併。
6. prod 需要晉升（[promote-prod.md](promote-prod.md)）。
7. 確認已解封（prod 範例）：

   ```bash
   kubectl --context twcc-prod -n chepb get sealedsecret chepb-app-secret \
     -o jsonpath='{.status.conditions[?(@.type=="Synced")].status}{"\n"}'
   ```

## 疑難排解

| 症狀 | 原因 | 處置 |
|------|------|------|
| 叢集仍是舊值 | 只改了 `.enc`、沒重新封裝（沒有守門比對兩者） | 重跑步驟 3，一起提交 |
| 某環境失敗、其輸出檔沒變 | 取不到該環境的公鑰憑證 | 修好連線後只重跑該環境 |
| 腳本回報缺 `LLM_API_KEY` | 來源檔少了該鍵 | 補回後重跑 |
| `Synced` 不是 `True` | 密文與叢集金鑰、名稱或 namespace 不符 | 用該區憑證重新封裝 |
