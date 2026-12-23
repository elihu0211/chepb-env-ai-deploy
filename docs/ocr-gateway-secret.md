---
type: how-to
applies-to: staging, prod
---

# 辨字閘道的連線機密與切換

給要把 backend（廢清書附件）與 parse-worker（知識庫整頁辨字）接上統一辨字閘道（`macos-ai-gateway`）的維運者。閘道在一台 Mac 上，經 Cloudflare Tunnel 以 HTTPS 對外；叢集只對它開一條 TCP 443 的出口。

[← 文件索引](README.md)

## 現況

| 項目 | 狀態 |
|------|------|
| 出口 | 能力標籤 `ocr-gateway-access`（`allow-ocr-gateway-access-egress`）：只開 443，排除 RFC1918、CGNAT、link-local。backend 與 parse-worker 已掛標籤 |
| 機密 | Secret `chepb-ocr-gateway`，鍵 `OCR_GATEWAY_URL`、`OCR_GATEWAY_API_KEY`。兩個工作負載以 `optional: true` 掛載，Secret 不存在時照常啟動 |
| 開關 | backend 的 `WASTE_REVIEW_OCR_ENABLED` 是 `"false"`（掃描頁不辨字），parse-worker 的 `KB_OCR_BACKEND` 是 `local`；兩區相同 |
| 主機名與金鑰 | 不進本庫明文（本庫公開）。只存在密文裡 |

這份機密沒有放進 `chepb-app-secret`：該 Secret 的加密來源 `.env.<env>.enc` 已落後叢集現值，[重新封裝流程在兩區都停用](reseal-prod-secret.md)。獨立的 Secret 不牽動它，作法同 `chepb-kb-sources-s3`。

## 失敗語意

閘道不可用時**不退回本機**：

- parse-worker：暫時性錯誤（逾時、429、5xx）讓文件走佇列退避，閘道恢復後從檢查點續跑；解析在這段期間暫停。
- backend：廢清書附件辨字回 503（閘道不可用）或 502（閘道回應異常），前端顯示錯誤。

目前沒有專屬告警：現有的 `chepb_kb_docs_parse_lag_seconds` 只在有人開啟知識庫統計端點時才更新，閘道停機時不會可靠地反映積壓；parse-worker 沒有 `/metrics`。要有可靠的告警，得先由 app 倉讓 backend 與 worker 輸出閘道呼叫結果的計數，再於本庫加規則。切換期間以日誌與佇列狀態人工觀察。

## 前提（人做）

1. 閘道主機上設定 `cloudflared`，只發布呼叫路徑，不發布 Admin UI 與管理路徑（閘道倉 `deploy/cloudflared.example.yml`）。
2. 為每個環境、每個呼叫方各核發一把 API key（staging 與 prod 分開，backend 與 parse-worker 分開時各一把），可個別撤銷。
3. 單次請求需在 125 秒內完成，否則 Cloudflare 回 524；客戶端逾時設在其下。

## 封裝並提交

staging 與 prod 各做一次，namespace 與公鑰憑證不同。金鑰與網址用互動輸入，不要寫進指令列或 shell 歷史：

```bash
ENV=staging                      # 或 prod
NS=$([ "$ENV" = staging ] && echo chepb-staging || echo chepb)
CERT=$(mktemp)

# 取公鑰憑證：staging 見 scripts/ops/reseal-secrets.sh 的 STAGING_CERT_URL；prod 經管理網路：
#   kubeseal --fetch-cert --context twcc-prod --controller-namespace sealed-secrets > "$CERT"

read -r  "?OCR_GATEWAY_URL: " URL
read -rs "?OCR_GATEWAY_API_KEY: " KEY; echo
kubectl create secret generic chepb-ocr-gateway \
  --from-literal=OCR_GATEWAY_URL="$URL" \
  --from-literal=OCR_GATEWAY_API_KEY="$KEY" \
  --namespace "$NS" --dry-run=client -o yaml \
| kubeseal --format yaml --cert "$CERT" --namespace "$NS" \
  > apps/overlays/$ENV/sealed-secrets/chepb-ocr-gateway.yaml
unset URL KEY; rm -f "$CERT"
```

再把檔名加進 `apps/overlays/$ENV/sealed-secrets/kustomization.yaml` 的 `resources`，開 PR（部署倉加 `automerge` 標籤）。密文綁名稱與 namespace，兩區不能互用。

## 切換順序

兩個開關互不相依，各自切換；都要機密先就位。兩個變數寫在兩區共用的清單，只開 staging 時把值寫進 `apps/overlays/staging/` 的 patch：改共用清單會隨下一次晉升帶到正式區。

### 知識庫（`KB_OCR_BACKEND`）

1. 離線對照知識庫樣本（277 頁）：字錯率不劣於本機、禁字違規為 0、方向校正有增益、429 與逾時在容忍範圍。門檻與結果記在 docs 倉的驗收文件。
2. 通過後 staging 設 `KB_OCR_BACKEND=gateway`，觀察知識庫佇列狀態與 parse-worker 日誌 `kb_parse_worker.ocr`。
3. staging 穩定後經 `promote-prod` 晉升；正式區的機密與切換值另開 PR，不直接改 prod。

### 廢清書附件（`WASTE_REVIEW_OCR_ENABLED`）

沒有本機辨字，也沒有對照模式：`"true"` 把檔案送閘道，`"false"` 掃描頁不辨字（[D36](decisions.md)）。

1. 確認該區的 backend 映像已支援這個變數；舊映像會忽略它，設了也不會送閘道。
2. staging 在 `apps/overlays/staging/patches/backend-deployment.yaml` 設 `"true"`，觀察 backend 日誌 `waste_review.ocr_service_error`。
3. 業主同意後才開正式區：把共用清單的值改成 `"true"`、刪掉 staging 的 patch，經 `promote-prod` 晉升。同意前共用清單維持 `"false"`。

## 資料界線

Cloudflare Tunnel 在邊緣解密，知識庫科室文件未遮蔽，頁面影像會經過 Cloudflare。這項取捨與《系統定位、使用角色與資料政策》SC-Q12 的決定有關；切 prod 前要有該決定。

廢清書附件的檔案同樣會經過 Cloudflare；正式區開啟前要先經業主同意。
