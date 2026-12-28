---
type: how-to
applies-to: staging, prod
---

# 辨字閘道的連線與 VPN 機密

給要讓 backend（廢清書附件）與 parse-worker（知識庫整頁辨字）連上統一辨字閘道（`macos-ai-gateway`）的維運者。連線在應用的系統設定頁填（[D43](decisions.md)），本庫只管網路出口與 VPN 端點。閘道在一台 Mac 上，叢集有兩條路徑連到它：網域與 VPN（[D37](decisions.md)）。兩區都先走網域（[D38](decisions.md)）。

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

走哪一條由系統設定「辨字閘道」的閘道網址決定。兩條可以同時架好；斷線時不會自動改走另一條，要由人換網址，因為兩條路徑能看到影像的對象不同。

| | 網域 | VPN |
|---|------|-----|
| 閘道網址 | `https://<主機名>`，不含 `/v1` | `http://chepb-ocr-vpn:4000` |
| 誰看得到影像 | 叢集、閘道主機、Cloudflare | 叢集、閘道主機 |
| 上限 | 125 秒內要回應，否則回 524；上傳 100 MB | 沒有額外上限 |
| 看得到的閘道路徑 | 只有呼叫路徑 | 全部，管理介面靠登入與管理金鑰擋 |
| 對外要開的埠 | 無 | 每區一個 UDP `31820`（叢集端） |
| 何時用 | 目前兩區都用 | 影像不能讓第三方看到時改用 |

## 現況

| 項目 | 狀態 |
|------|------|
| 連線與啟用 | 系統設定頁，存在各區的應用資料庫。網址、金鑰與啟用狀態不在本庫，清單也沒有對應的環境變數 |
| 網路政策 | 能力標籤 `ocr-gateway-access` 能連網際網路的 443（排除私有網段）與 `chepb-ocr-vpn` 的 4000。backend 與 parse-worker 已掛標籤 |
| VPN 端點 | 叢集端在 [`apps/base/ocr-vpn/`](../apps/base/ocr-vpn/)：副本數 `0`，密文就位才改成 `1`。閘道主機端由閘道倉提供 |
| VPN 機密 | Secret `chepb-ocr-vpn`：這一端的私鑰、閘道主機的公鑰、兩端的 VPN 位址 |
| 主機名、位址與金鑰 | 不寫進本庫明文（本庫公開） |

## 失敗語意

閘道不可用時**不退回本機**：

- parse-worker：暫時性錯誤（逾時、429、5xx）讓文件走佇列退避，閘道恢復後從檢查點續跑；解析在這段期間暫停。
- backend：廢清書附件在上傳後於背景逐頁辨字。讀不到的頁記下原因，其他頁照常；整份都讀不到，這個檔案才算讀取失敗。閘道恢復後不會自動重讀，要由承辦重新讀取。

走 VPN 而閘道主機離線時，`chepb-ocr-vpn` 的 pod 仍是 Ready（原因見 [D37](decisions.md)），呼叫端要等到自己的逾時才會失敗，不會立刻被拒絕連線。

目前沒有專屬告警：現有的 `chepb_kb_docs_parse_lag_seconds` 只在有人開啟知識庫統計端點時才更新，閘道停機時不會可靠地反映積壓；parse-worker 沒有 `/metrics`。要有可靠的告警，得先由 app 倉讓 backend 與 worker 輸出閘道呼叫結果的計數，再於本庫加規則。在那之前以日誌與佇列狀態人工觀察。

## 在系統設定填連線

閘道為每個環境各核發 API key（staging 與 prod 分開），可個別撤銷。

1. 在該區的系統設定頁打開「辨字閘道」，網址照[選路徑](#選路徑)的表填，填入這一區的金鑰。
2. 執行連線測試，通過後儲存。
3. 啟用範圍照頁面上的說明設定。

存檔即生效，不用改清單或重啟 pod。兩區的資料庫各自獨立，各填一次。

## 走網域

1. 閘道主機照閘道倉 `docs/zh-TW/deploy-server.md` 步驟 10 設定 `cloudflared`，只發布呼叫路徑。
2. 從叢集外確認。依序要得到 401 與 404：

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' https://<主機名>/v1/models
   ```

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' https://<主機名>/ui
   ```

3. 以 `https://<主機名>` [在系統設定填連線](#在系統設定填連線)。

## 走 VPN

這一節是叢集端。閘道主機端的安裝、金鑰、設定與常駐由閘道倉負責，照它的 `docs/zh-TW/deploy-server.md` 步驟 10「改用 WireGuard」；閘道倉還沒有這一節時，不能啟用 VPN。

### 前提（人做）

1. 選三個 VPN 位址：閘道主機、測試區、正式區各一個 `/32`。用私有網段，避開叢集的 pod 與 service 網段，以及閘道主機所在的區域網路。下面的範例用文件保留網段 `192.0.2.0/24`，實際值不寫進本庫。
2. 該區的對外防火牆（雲端是安全性群組）放行 **UDP 31820** 到節點，不限來源。閘道主機不用開埠。
3. 確認該區沒有別的 Service 占用 31820：

   ```bash
   kubectl --context <kubectl-context> get svc -A | grep 31820
   ```

4. 安裝 `wg` 與 `kubeseal`：`brew install wireguard-tools kubeseal`。

### 1. 和閘道主機交換資料

私鑰留在產生它的那一端，只交換公鑰：

| 閘道主機給叢集 | 叢集給閘道主機 |
|----------------|----------------|
| 公鑰 | 公鑰（下一步封裝時印出來） |
| VPN 位址 | 這一區的 VPN 位址 |
| | `Endpoint`：這一區的對外位址加埠 `31820`，優先寫固定 IP |

兩端的 `MTU` 都是 `1280`：叢集的 pod 網卡是 1450，扣掉外層標頭後，WireGuard 預設的 1420 會被切片。

### 2. 封裝叢集端的機密

staging 與 prod 各做一次，namespace 與公鑰憑證不同。以下在 zsh 執行。最後印出來的是叢集這一端的公鑰，交給閘道主機；私鑰只留在密文裡，要換就重做一次：

```bash
ENV=staging                      # 或 prod
NS=$([ "$ENV" = staging ] && echo chepb-staging || echo chepb)
CERT=$(mktemp)

# 取公鑰憑證：staging 見 scripts/ops/reseal-secrets.sh 的 STAGING_CERT_URL；prod 經管理網路：
#   kubeseal --fetch-cert --context twcc-prod --controller-namespace sealed-secrets > "$CERT"
```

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

全部通過，才把系統設定的閘道網址換成 VPN。每一項都不需要人動手恢復：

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
2. 在[系統設定](#在系統設定填連線)換成新的網址，連線測試通過後儲存。

退回原路徑做法相同。

## 資料界線

- **走網域**（目前）：Cloudflare 在自己的節點解密，頁面影像與辨字結果會經過這個第三方。
- **走 VPN**：只在叢集與閘道主機兩端解密。
- **知識庫**：科室文件未遮蔽，兩條路徑都會離開叢集；切 prod 前要有《系統定位、使用角色與資料政策》SC-Q12 的決定。
- **廢清書附件**：掃描檔可能夾帶身分證明頁。正式區開啟前要定案 `CI-29`（影像、辨識結果與判定紀錄的保存年限與銷毀方式）；測試區不要放真實案件。
