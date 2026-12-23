---
type: how-to
applies-to: staging, prod
---

# 辨字閘道的連線、機密與切換

給要把 backend（廢清書附件）與 parse-worker（知識庫整頁辨字）接上統一辨字閘道（`macos-ai-gateway`）的維運者。閘道在一台 Mac 上，叢集經 WireGuard 連到它，不經第三方（[D37](decisions.md)）。

[← 文件索引](README.md)

## 現況

```mermaid
---
config:
  look: neo
---
flowchart LR
    subgraph cluster["叢集（每區各一份）"]
        app["backend、parse-worker"] -->|"TCP 4000"| vpn["chepb-ocr-vpn<br/>wireproxy"]
    end
    subgraph mac["閘道主機（Mac）"]
        wp["wireproxy"] -->|"127.0.0.1:4000"| gw["辨字閘道"]
    end
    wp -.->|"WireGuard，主動連入 UDP 31820"| vpn
    vpn ==>|"辨字請求走同一條通道"| wp
```

| 項目 | 狀態 |
|------|------|
| VPN 端點 | [`apps/base/ocr-vpn/`](../apps/base/ocr-vpn/)：副本數 `0`，等密文就位才改成 `1` |
| 對外埠 | 每區一個 NodePort UDP `31820`，由閘道主機連入；閘道主機不用開埠 |
| 網路政策 | 能力標籤 `ocr-gateway-access` 只能連 `chepb-ocr-vpn` 的 4000（backend 與 parse-worker 已掛標籤）；`chepb-ocr-vpn` 只收 WireGuard 的 UDP 與這些 pod 的 4000 |
| VPN 機密 | Secret `chepb-ocr-vpn`：這一端的私鑰、閘道主機的公鑰、兩端的 VPN 位址 |
| 閘道機密 | Secret `chepb-ocr-gateway`，鍵 `OCR_GATEWAY_URL`、`OCR_GATEWAY_API_KEY`。兩個工作負載以 `optional: true` 掛載，Secret 不存在時照常啟動 |
| 開關 | backend 的 `WASTE_REVIEW_OCR_ENABLED` 是 `"false"`（掃描頁不辨字），parse-worker 的 `KB_OCR_BACKEND` 是 `local`；兩區相同 |
| 位址與金鑰 | 不進本庫明文（本庫公開）。只存在密文與各主機上 |

這些機密沒有放進 `chepb-app-secret`：該 Secret 的加密來源 `.env.<env>.enc` 已落後叢集現值，[重新封裝流程在兩區都停用](reseal-prod-secret.md)。獨立的 Secret 不牽動它，作法同 `chepb-kb-sources-s3`。

## 失敗語意

閘道不可用時**不退回本機**：

- parse-worker：暫時性錯誤（逾時、429、5xx）讓文件走佇列退避，閘道恢復後從檢查點續跑；解析在這段期間暫停。
- backend：廢清書附件辨字回 503（閘道不可用）或 502（閘道回應異常），前端顯示錯誤。

閘道主機離線時，`chepb-ocr-vpn` 的 pod 仍是 Ready（原因見 [D37](decisions.md)），呼叫端要等到自己的逾時才會失敗，不會立刻被拒絕連線。

目前沒有專屬告警：現有的 `chepb_kb_docs_parse_lag_seconds` 只在有人開啟知識庫統計端點時才更新，閘道停機時不會可靠地反映積壓；parse-worker 沒有 `/metrics`。要有可靠的告警，得先由 app 倉讓 backend 與 worker 輸出閘道呼叫結果的計數，再於本庫加規則。切換期間以日誌與佇列狀態人工觀察。

## 前提（人做）

1. 選三個 VPN 位址：閘道主機、測試區、正式區各一個 `/32`。用私有網段，避開叢集的 pod 與 service 網段，以及閘道主機所在的區域網路。下面的範例用文件保留網段 `192.0.2.0/24`，實際值不寫進本庫。
2. 每一區的對外防火牆（雲端是安全性群組）放行 **UDP 31820** 到節點，不限來源。
3. 閘道為每個環境、每個呼叫方各核發一把 API key（staging 與 prod 分開，backend 與 parse-worker 分開時各一把），可個別撤銷。

私鑰在使用它的那一端產生，不傳給對方；兩端只交換公鑰。需要 `wg`（`brew install wireguard-tools`）。

## 1. 設定閘道主機

1. 從 [wireproxy 的發行頁](https://github.com/windtf/wireproxy/releases)下載 macOS 版，用同頁的 `checksums.txt` 核對後放進 `~/.local/bin/wireproxy`。
2. 產生這台的金鑰，印出來的是公鑰，封裝叢集機密時要用：

   ```bash
   mkdir -p -m 700 ~/.wireproxy && (umask 077; wg genkey > ~/.wireproxy/private.key) && wg pubkey < ~/.wireproxy/private.key
   ```

3. 寫 `~/.wireproxy/wireproxy.conf`，權限設 `600`。先做一區也可以，另一區的 `[Peer]` 之後再加：

   ```ini
   [Interface]
   Address = 192.0.2.1/32
   PrivateKey = <這台的私鑰>
   MTU = 1280

   # 測試區
   [Peer]
   PublicKey = <測試區的公鑰>
   Endpoint = <測試區的對外位址>:31820
   AllowedIPs = 192.0.2.2/32
   PersistentKeepalive = 25

   # 正式區
   [Peer]
   PublicKey = <正式區的公鑰>
   Endpoint = <正式區的對外位址>:31820
   AllowedIPs = 192.0.2.3/32
   PersistentKeepalive = 25

   # 從 WireGuard 進來的 4000 轉給本機的閘道
   [TCPServerTunnel]
   ListenPort = 4000
   Target = 127.0.0.1:4000
   ```

   `PersistentKeepalive` 不能省：連線只能由這一端發起，靠它維持防火牆與 NAT 的對應。

4. 檢查設定檔：

   ```bash
   ~/.local/bin/wireproxy --configtest --config ~/.wireproxy/wireproxy.conf
   ```

5. 寫 `~/Library/LaunchAgents/local.wireproxy.plist`，讓它登入時啟動、結束就重開：

   ```xml
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
     <key>Label</key><string>local.wireproxy</string>
     <key>ProgramArguments</key>
     <array>
       <string>/Users/<帳號>/.local/bin/wireproxy</string>
       <string>--config</string>
       <string>/Users/<帳號>/.wireproxy/wireproxy.conf</string>
     </array>
     <key>RunAtLoad</key><true/>
     <key>KeepAlive</key><true/>
     <key>StandardErrorPath</key><string>/Users/<帳號>/Library/Logs/wireproxy.log</string>
   </dict>
   </plist>
   ```

   ```bash
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.wireproxy.plist
   ```

## 2. 封裝並提交叢集的機密

staging 與 prod 各做一次，namespace 與公鑰憑證不同。以下在 zsh 執行；金鑰用互動輸入，不要寫進指令列或 shell 歷史。

準備該區的憑證：

```bash
ENV=staging                      # 或 prod
NS=$([ "$ENV" = staging ] && echo chepb-staging || echo chepb)
CERT=$(mktemp)

# 取公鑰憑證：staging 見 scripts/ops/reseal-secrets.sh 的 STAGING_CERT_URL；prod 經管理網路：
#   kubeseal --fetch-cert --context twcc-prod --controller-namespace sealed-secrets > "$CERT"
```

VPN 機密。最後印出來的是這一區的公鑰，填進閘道主機設定檔對應的 `[Peer]`；私鑰只留在密文裡，要換就重做一次：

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

閘道機密。`OCR_GATEWAY_URL` 兩區都是叢集內的 `http://chepb-ocr-vpn:4000`，加密由 WireGuard 負責：

```bash
read -rs "?OCR_GATEWAY_API_KEY: " KEY; echo
kubectl create secret generic chepb-ocr-gateway --from-env-file=/dev/stdin \
  --namespace "$NS" --dry-run=client -o yaml <<EOF | kubeseal --format yaml --cert "$CERT" --namespace "$NS" \
  > apps/overlays/$ENV/sealed-secrets/chepb-ocr-gateway.yaml
OCR_GATEWAY_URL=http://chepb-ocr-vpn:4000
OCR_GATEWAY_API_KEY=$KEY
EOF
unset KEY; rm -f "$CERT"
```

在同一個 PR（部署倉加 `automerge` 標籤）完成三件事：

1. 兩個檔名加進 `apps/overlays/$ENV/sealed-secrets/kustomization.yaml` 的 `resources`。
2. 在 `apps/overlays/$ENV/kustomization.yaml` 把 VPN 端點打開。沒有密文就先開，pod 起不來，會卡住整區的同步：

   ```yaml
   replicas:
     - name: chepb-ocr-vpn
       count: 1
   ```

3. 跑 `ci/scripts/check-$ENV-quota-headroom.py`；配額不足時加 `--write`（[容量設定](../capacity/README.md)）。

密文綁名稱與 namespace，兩區不能互用。之後重新封裝 `chepb-ocr-vpn` 時，把 [`deployment.yaml`](../apps/base/ocr-vpn/deployment.yaml) 的 `chepb.io/restart-generation` 加一，pod 才會讀到新值。

## 3. 確認連線

`last_handshake_time_sec` 不是 `0`，代表閘道主機已經連進來：

```bash
kubectl --context <kubectl-context> -n <namespace> port-forward deploy/chepb-ocr-vpn 9080 4000
```

```bash
curl -s http://127.0.0.1:9080/metrics | grep last_handshake_time_sec
```

再經通道打閘道的存活檢查，不需要 API key：

```bash
curl -s http://127.0.0.1:4000/health/liveliness
```

| 現象 | 先查 |
|------|------|
| `last_handshake_time_sec=0` | 對外防火牆的 UDP 31820、閘道主機的 `Endpoint`、兩端的公鑰是否互相對應 |
| 有握手，存活檢查沒有回應 | 兩端的 `AllowedIPs` 是否是對方的 VPN 位址、閘道主機的 `Target`、閘道是否在執行 |
| pod 重建後短暫不通 | 閘道主機要重新握手；依 WireGuard 的計時，最慢約兩到三分鐘自己恢復 |

## 切換順序

兩個開關互不相依，各自切換；都要先[確認連線](#3-確認連線)。兩個變數寫在兩區共用的清單，只開 staging 時把值寫進 `apps/overlays/staging/` 的 patch：改共用清單會隨下一次晉升帶到正式區。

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

頁面影像與辨字結果只在叢集與閘道主機兩端解密，中間不經第三方。知識庫科室文件未遮蔽，仍會離開叢集送到閘道主機；切 prod 前要有《系統定位、使用角色與資料政策》SC-Q12 的決定。

廢清書附件的檔案同樣會送到閘道主機；正式區開啟前要先經業主同意。
