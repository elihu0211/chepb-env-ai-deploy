---
type: how-to
applies-to: staging, prod
---

# 辨字閘道的連線、機密與切換

給要把 backend（廢清書附件）與 parse-worker（知識庫整頁辨字）接上統一辨字閘道（`macos-ai-gateway`）的維運者。閘道在一台 Mac 上，叢集有兩條路徑連到它：網域與 VPN（[D37](decisions.md)）。兩區都先走網域（[D38](decisions.md)）。

[← 文件索引](README.md)

## 選路徑

```mermaid
---
config:
  look: neo
---
flowchart LR
    subgraph cluster["叢集（每區各一份）"]
        app["backend、parse-worker"]
        vpn["chepb-ocr-vpn<br/>wireproxy"]
    end
    cf["Cloudflare"]
    subgraph mac["閘道主機（Mac）"]
        cfd["cloudflared"]
        wp["wireproxy"]
        gw["辨字閘道<br/>127.0.0.1:4000"]
    end
    app -->|"網域：HTTPS 443"| cf --> cfd --> gw
    app -->|"VPN：TCP 4000"| vpn ==>|"WireGuard"| wp --> gw
```

走哪一條由 Secret `chepb-ocr-gateway` 的 `OCR_GATEWAY_URL` 決定。兩條可以同時架好；斷線時不會自動改走另一條，要由人換網址，因為兩條路徑能看到影像的對象不同。

| | 網域 | VPN |
|---|------|-----|
| `OCR_GATEWAY_URL` | `https://<主機名>`，不含 `/v1` | `http://chepb-ocr-vpn:4000` |
| 誰看得到影像 | 叢集、閘道主機、Cloudflare | 叢集、閘道主機 |
| 上限 | 125 秒內要回應，否則回 524；上傳 100 MB | 沒有額外上限 |
| 看得到的閘道路徑 | 只有呼叫路徑 | 全部，管理介面靠登入與管理金鑰擋 |
| 對外要開的埠 | 無 | 每區一個 UDP `31820`（叢集端） |
| 何時用 | 目前兩區都用 | 影像不能讓第三方看到時改用 |

## 現況

| 項目 | 狀態 |
|------|------|
| 網路政策 | 能力標籤 `ocr-gateway-access` 能連網際網路的 443（排除私有網段）與 `chepb-ocr-vpn` 的 4000。backend 與 parse-worker 已掛標籤 |
| VPN 端點 | 叢集端在 [`apps/base/ocr-vpn/`](../apps/base/ocr-vpn/)：副本數 `0`，密文就位才改成 `1`。閘道主機端由閘道倉提供 |
| 閘道機密 | Secret `chepb-ocr-gateway`，鍵 `OCR_GATEWAY_URL`、`OCR_GATEWAY_API_KEY`。兩個工作負載以 `optional: true` 掛載，Secret 不存在時照常啟動 |
| VPN 機密 | Secret `chepb-ocr-vpn`：這一端的私鑰、閘道主機的公鑰、兩端的 VPN 位址 |
| 開關 | backend 的 `WASTE_REVIEW_OCR_ENABLED`：測試區 `"true"`，正式區 `"false"`（掃描頁不辨字）。parse-worker 的 `KB_OCR_BACKEND` 兩區都是 `local` |
| 主機名、位址與金鑰 | 不進本庫明文（本庫公開）。只存在密文與各主機上 |

這些機密沒有放進 `chepb-app-secret`：該 Secret 的加密來源 `.env.<env>.enc` 已落後叢集現值，[重新封裝流程在兩區都停用](reseal-prod-secret.md)。獨立的 Secret 不牽動它，作法同 `chepb-kb-sources-s3`。

## 失敗語意

閘道不可用時**不退回本機**：

- parse-worker：暫時性錯誤（逾時、429、5xx）讓文件走佇列退避，閘道恢復後從檢查點續跑；解析在這段期間暫停。
- backend：廢清書附件在上傳後於背景逐頁辨字。讀不到的頁記下原因，其他頁照常；整份都讀不到，這個檔案才算讀取失敗。閘道恢復後不會自動重讀，要由承辦重新讀取。

走 VPN 而閘道主機離線時，`chepb-ocr-vpn` 的 pod 仍是 Ready（原因見 [D37](decisions.md)），呼叫端要等到自己的逾時才會失敗，不會立刻被拒絕連線。

目前沒有專屬告警：現有的 `chepb_kb_docs_parse_lag_seconds` 只在有人開啟知識庫統計端點時才更新，閘道停機時不會可靠地反映積壓；parse-worker 沒有 `/metrics`。要有可靠的告警，得先由 app 倉讓 backend 與 worker 輸出閘道呼叫結果的計數，再於本庫加規則。切換期間以日誌與佇列狀態人工觀察。

## 準備封裝

閘道為每個環境、每個呼叫方各核發一把 API key（staging 與 prod 分開，backend 與 parse-worker 分開時各一把），可個別撤銷。

staging 與 prod 各做一次，namespace 與公鑰憑證不同。以下在 zsh 執行；金鑰用互動輸入，不要寫進指令列或 shell 歷史。

```bash
ENV=staging                      # 或 prod
NS=$([ "$ENV" = staging ] && echo chepb-staging || echo chepb)
CERT=$(mktemp)

# 取公鑰憑證：staging 見 scripts/ops/reseal-secrets.sh 的 STAGING_CERT_URL；prod 經管理網路：
#   kubeseal --fetch-cert --context twcc-prod --controller-namespace sealed-secrets > "$CERT"
```

封裝閘道機密，兩條路徑都要。網址照[選路徑](#選路徑)的表填：

```bash
read -r  "?OCR_GATEWAY_URL: " URL
read -rs "?OCR_GATEWAY_API_KEY: " KEY; echo
kubectl create secret generic chepb-ocr-gateway --from-env-file=/dev/stdin \
  --namespace "$NS" --dry-run=client -o yaml <<EOF | kubeseal --format yaml --cert "$CERT" --namespace "$NS" \
  > apps/overlays/$ENV/sealed-secrets/chepb-ocr-gateway.yaml
OCR_GATEWAY_URL=$URL
OCR_GATEWAY_API_KEY=$KEY
EOF
unset URL KEY
```

把檔名加進 `apps/overlays/$ENV/sealed-secrets/kustomization.yaml` 的 `resources`，開 PR（部署倉加 `automerge` 標籤）。密文綁名稱與 namespace，兩區不能互用。

## 走網域

1. 閘道主機照閘道倉 `docs/zh-TW/deploy-server.md` 步驟 10 設定 `cloudflared`，只發布呼叫路徑。
2. 從叢集外確認。依序要得到 401 與 404：

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' https://<主機名>/v1/models
   ```

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' https://<主機名>/ui
   ```

3. 以 `https://<主機名>` [封裝閘道機密](#準備封裝)，再照[切換順序](#切換順序)打開開關。

## 走 VPN

這一節是叢集端。閘道主機端的安裝、金鑰、設定與常駐由閘道倉負責，照它的 `docs/zh-TW/deploy-server.md` 步驟 10「改用 WireGuard」；閘道倉還沒有這一節時，不能啟用 VPN。

### 前提（人做）

1. 選三個 VPN 位址：閘道主機、測試區、正式區各一個 `/32`。用私有網段，避開叢集的 pod 與 service 網段，以及閘道主機所在的區域網路。下面的範例用文件保留網段 `192.0.2.0/24`，實際值不寫進本庫。
2. 該區的對外防火牆（雲端是安全性群組）放行 **UDP 31820** 到節點，不限來源。閘道主機不用開埠。
3. 確認該區沒有別的 Service 占用 31820：

   ```bash
   kubectl --context <kubectl-context> get svc -A | grep 31820
   ```

4. 安裝 `wg`：`brew install wireguard-tools`。

### 1. 和閘道主機交換資料

私鑰留在產生它的那一端，只交換公鑰：

| 閘道主機給叢集 | 叢集給閘道主機 |
|----------------|----------------|
| 公鑰 | 公鑰（下一步封裝時印出來） |
| VPN 位址 | 這一區的 VPN 位址 |
| | `Endpoint`：這一區的對外位址加埠 `31820`，優先寫固定 IP |

兩端的 `MTU` 都是 `1280`：叢集的 pod 網卡是 1450，扣掉外層標頭後，WireGuard 預設的 1420 會被切片。

### 2. 封裝叢集端的機密

先照[準備封裝](#準備封裝)設好 `ENV`、`NS`、`CERT`，並以 `http://chepb-ocr-vpn:4000` 封裝閘道機密，加密由 WireGuard 負責。再封裝 VPN 機密。最後印出來的是叢集這一端的公鑰，交給閘道主機；私鑰只留在密文裡，要換就重做一次：

```bash
read -r "?這一區的 VPN 位址（例 192.0.2.2/32）: " WG_ADDRESS
read -r "?閘道主機的 VPN 位址，不含 /32（例 192.0.2.1）: " WG_PEER
read -r "?閘道主機的公鑰: " WG_PEER_PUBLIC_KEY
WG_PRIVATE_KEY=$(wg genkey)
kubectl create secret generic chepb-ocr-vpn --from-env-file=/dev/stdin \
  --namespace "$NS" --dry-run=client -o yaml <<EOF | kubeseal --format yaml --cert "$CERT" --namespace "$NS" \
  > apps/overlays/$ENV/sealed-secrets/chepb-ocr-vpn.yaml
WG_ADDRESS=$WG_ADDRESS
WG_PRIVATE_KEY=$WG_PRIVATE_KEY
WG_PEER_PUBLIC_KEY=$WG_PEER_PUBLIC_KEY
WG_PEER_ALLOWED_IPS=$WG_PEER/32
WG_TARGET=$WG_PEER:4000
EOF
wg pubkey <<< "$WG_PRIVATE_KEY"; unset WG_PRIVATE_KEY
```

在同一個 PR 完成三件事：

1. 檔名加進 `apps/overlays/$ENV/sealed-secrets/kustomization.yaml` 的 `resources`。
2. 在 `apps/overlays/$ENV/kustomization.yaml` 把 VPN 端點打開。沒有密文就先開，pod 起不來，會卡住整區的同步：

   ```yaml
   replicas:
     - name: chepb-ocr-vpn
       count: 1
   ```

3. 跑 `ci/scripts/check-$ENV-quota-headroom.py`；配額不足時加 `--write`（[容量設定](../capacity/README.md)）。

之後重新封裝 `chepb-ocr-vpn` 時，把 [`deployment.yaml`](../apps/base/ocr-vpn/deployment.yaml) 的 `chepb.io/restart-generation` 加一，pod 才會讀到新值。

### 3. 確認連線

`last_handshake_time_sec` 不是 `0`，代表閘道主機已經連進來：

```bash
kubectl --context <kubectl-context> -n <namespace> port-forward deploy/chepb-ocr-vpn 9080 4000
```

```bash
curl -s http://127.0.0.1:9080/metrics | grep last_handshake_time_sec
```

再經通道打閘道的存活檢查，不需要 API key。在閘道主機以外的機器執行，否則 4000 埠會和閘道相衝：

```bash
curl -s http://127.0.0.1:4000/health/liveliness
```

| 現象 | 先查 |
|------|------|
| `last_handshake_time_sec=0` | 對外防火牆的 UDP 31820、閘道主機的 `Endpoint`、兩端的公鑰是否互相對應 |
| 有握手，存活檢查沒有回應 | 兩端的 `AllowedIPs` 是否是對方的 VPN 位址、閘道主機的 `Target`、閘道是否在執行 |
| pod 重建後短暫不通 | 閘道主機要重新握手；依 WireGuard 的計時，最慢約兩到三分鐘自己恢復 |

### 4. 驗收穩定性

全部通過，才把 `OCR_GATEWAY_URL` 換成 VPN。每一項都不需要人動手恢復：

| 做什麼 | 通過條件 |
|--------|----------|
| 在閘道主機結束 VPN 的行程 | 一分鐘內存活檢查恢復 |
| 閘道主機斷網十分鐘再接回 | 接回後十分鐘內恢復 |
| 閘道主機重開機並登入桌面 | 十分鐘內恢復 |
| 重建 `chepb-ocr-vpn` 的 pod | 十分鐘內恢復 |
| 停掉其中一區的 `chepb-ocr-vpn` | 另一區不中斷 |
| 連續執行 24 小時 | 每次查，`last_handshake_time_sec` 都在三分鐘以內 |

## 換路徑

1. 確認新的路徑已經通：網域看[走網域](#走網域)的兩個 `curl`，VPN 看[驗收穩定性](#4-驗收穩定性)。
2. 以新的網址重新[封裝閘道機密](#準備封裝)。
3. 同一個 PR 把 backend 與 parse-worker 的 pod 註記 `chepb.io/restart-generation` 加一（沒有就在 `apps/overlays/$ENV/patches/` 加上）。環境變數只在啟動時讀，只換 Secret 不會生效。

退回原路徑做法相同。

## 切換順序

兩個開關互不相依，各自切換；都要選定的路徑先通、閘道機密先就位。兩個變數寫在兩區共用的清單，只開 staging 時把值寫進 `apps/overlays/staging/` 的 patch：改共用清單會隨下一次晉升帶到正式區。

### 知識庫（`KB_OCR_BACKEND`）

1. 離線對照知識庫樣本（277 頁）：字錯率不劣於本機、禁字違規為 0、方向校正有增益、429 與逾時在容忍範圍。門檻與結果記在 docs 倉的驗收文件。
2. 通過後 staging 設 `KB_OCR_BACKEND=gateway`，觀察知識庫佇列狀態與 parse-worker 日誌 `kb_parse_worker.ocr`。
3. staging 穩定後經 `promote-prod` 晉升；正式區的機密與切換值另開 PR，不直接改 prod。

### 廢清書附件（`WASTE_REVIEW_OCR_ENABLED`）

沒有本機辨字，也沒有對照模式：`"true"` 把掃描頁送閘道，每個請求一頁；`"false"` 掃描頁不辨字（[D36](decisions.md)）。

1. 確認該區部署的 app 版本，測試區與正式區各自確認：
   - backend 映像已支援這個變數。舊映像會忽略它，設了也不會送閘道。
   - 已包含新的審閱畫面：承辦看得到辨識結果，也能重新讀取。辨識在上傳後於背景執行；沒有畫面時，掃描檔照樣送到閘道，承辦卻看不到結果，也無法重讀。
2. staging 在 `apps/overlays/staging/patches/backend-deployment.yaml` 設 `"true"`，上傳合成的掃描檔，觀察 backend 日誌：
   - `waste_review.page_scan_failed`：單頁讀不到，`code` 是原因，例如 `timeout`、`unreachable`、`http_<狀態碼>`。
   - `waste_review.recognition_finished`：整份結束，`error` 有值代表整份讀取失敗。沒有值時仍可能有個別頁讀不到，要和上一項一起看。
3. 正式區部署的版本也通過第 1 步，且 `CI-29`（影像、辨識結果與判定紀錄的保存年限與銷毀方式）已定案，才開正式區：把共用清單的值改成 `"true"`、刪掉 staging 的 patch，經 `promote-prod` 晉升。在那之前，共用清單維持 `"false"`。

## 資料界線

- **走網域**（目前）：Cloudflare 在自己的節點解密，頁面影像與辨字結果會經過這個第三方。
- **走 VPN**：只在叢集與閘道主機兩端解密。
- **知識庫**：科室文件未遮蔽，兩條路徑都會離開叢集；切 prod 前要有《系統定位、使用角色與資料政策》SC-Q12 的決定。
- **廢清書附件**：掃描檔可能夾帶身分證明頁。正式區開啟前要定案 `CI-29`（影像、辨識結果與判定紀錄的保存年限與銷毀方式）；測試區不要放真實案件。
