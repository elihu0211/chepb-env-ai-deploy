# k3s node host

k3s 節點**主機層**設定：手動在節點上套用的一次性設定，納入版控是為了可重現、可 review。**不屬 GitOps 範圍**——Argo CD 只管叢集內的 API 物件，這一層在 API server 之下。新增節點時須各套用一次，不會隨叢集自動散佈。

[← infra](../README.md)

| 檔案 | 內容 | 套用後是否重啟 k3s |
|------|------|--------------------|
| `registries.yaml` | containerd registry mirror | 否 |
| `kubelet/`、`apply-kubelet-config.sh` | kubelet 資源保留、驅逐門檻、image GC | 是 |
| `apply-sandbox-pin.sh` | sandbox（pause）映像的 pinned 設定 | 是 |
| `data-disk/`、`apply-data-disk-grow.sh` | 雲端擴盤後自動把 ext4／xfs 線上擴到整顆 | 否 |
| `sshd/`、`apply-node-hardening.sh` | SSH 延遲最佳化、CIS 硬化與屏蔽 rpcbind | 否 |
| `install-cni-portmap.sh` | 安裝 CNI portmap plugin（供 Cilium hostPort 支援） | 否 |

## Registry mirror

預設情況下，節點上每個映像都各自對外拉取，任一上游不可用或撤下 tag 就會使整個叢集無法建立新 pod。`registries.yaml` 將上游 registry 導向 [`ci-runner-host/`](../ci-runner-host/README.md) 提供的 pull-through cache，`endpoint` 只列 mirror：mirror 回錯誤時 containerd 會自動回退到上游，mirror 掛掉不會變成新的單點故障。專案私有 registry 的映像走 `imagePullSecret`，不改道。

containerd **每次 pull 都會重讀** `certs.d/<registry>/hosts.toml`，寫入後即刻生效，不需重啟 k3s。

> ⚠ `certs.d` 的位置一律從節點自己的 containerd config 讀出（`config_path`），不要寫死：k3s 的 data-dir 各機不同，寫死路徑會**靜默失效**——`mkdir`／`tee` 都成功、檔案內容也對，但 containerd 讀的是另一個位置，沒有任何錯誤訊息。

```bash
# 1. 放置宣告式設定（k3s 下次啟動時會依它重新生成 certs.d）
sudo cp registries.yaml /etc/rancher/k3s/registries.yaml

# 2. 取得節點自己的 certs.d 位置
CONF=$(sudo find <data-dir>/agent -maxdepth 3 -name config.toml | head -1)
C=$(sudo grep -oP 'config_path\s*=\s*"\K[^"]+' "$CONF")
[ -n "$C" ] || { echo "讀不到 config_path，中止"; exit 1; }

# 3. 為 registries.yaml 列出的每個 registry 生成 hosts.toml，免重啟即生效
sudo mkdir -p "$C/<registry>"
sudo tee "$C/<registry>/hosts.toml" >/dev/null <<TOML
server = "<上游位址>"

[host."http://<mirror-host>:<port>"]
  capabilities = ["pull", "resolve"]
  skip_verify = true
TOML
```

Mirror 位址與各 registry 的埠號以 `registries.yaml` 為準，並須與 `ci-runner-host/docker-compose.registry-mirrors.yml` 一致。

**驗證**：不要只看 `crictl pull` 成功——節點上已有該映像時它直接回 `Image is up to date`，沒有碰網路，證明不了 mirror 有被走到。改拿一個 mirror **尚未快取**的 repo，比對拉取前後 mirror 的 catalog：

```bash
CAT="http://<mirror-host>:<port>/v2/_catalog?n=1000"
curl -s "$CAT" | tr ',' '\n' | grep <repo>      # 拉之前：應為空
sudo k3s crictl pull <registry>/<repo>:<tag>
curl -s "$CAT" | tr ',' '\n' | grep <repo>      # 拉之後：出現＝走了 mirror
sudo k3s crictl rmi <registry>/<repo>:<tag>     # 清掉驗證用映像
```

## sandbox 映像的 pinned

k3s 預設把 `pinned_images.sandbox` 寫成**簡名** `rancher/mirrored-pause:3.6`。containerd 的 CRI 對 pull 的參照先正規化成 `docker.io/rancher/mirrored-pause:3.6`，再與 `pinned_images` 做**字串全等**比對（[`getLabels`](https://github.com/containerd/containerd/blob/v2.2.3/internal/cri/server/images/image_pull.go)；containerd 的設定註解也寫明 pinned image 要用含 domain 的完整名稱），兩邊永遠對不上，映像拿不到 `io.cri-containerd.pinned` 標籤，CRI 回報 `pinned: false`。

後果：sandbox 映像不屬於任何 container，kubelet 的 image GC 把它當成「從沒被使用過」的一般映像。

- `imageMaximumGCAge`（`kubelet/*/50-chepb-node.conf` 的 168h）：`freeOldImages` 對 `lastUsed` 為零值的映像沒有最短存活保護，kubelet 啟動滿 7 天後，**每一輪（5 分鐘）GC 都刪一次**，與磁碟用量無關。staging 實測 `kubelet_image_garbage_collected_total{reason="age"}` 在 kubelet 啟動滿 7 天後每 5 分鐘加 1。
- 空間型 GC（imagefs ≥ 70%）同樣不保護它；正式區 imagefs 與 PVC 同碟，這條路徑更容易觸發。
- 刪掉之後，下一個建 sandbox 的 pod 才會經 registry mirror 重拉，等於每 5 分鐘有一段映像不在的窗口，也是 2026-09-02 `FailedCreatePodSandBox` 事故的同一個脆弱點（當時的刪除者是 `crictl rmi --prune`）。

修法是讓 `pinned_images.sandbox` 變成完整名稱：`config.yaml` 加 `pause-image: docker.io/rancher/mirrored-pause:3.6`（k3s 的 [`--pause-image`](https://docs.k3s.io/cli/server)，模板原樣寫進 `pinned_images.sandbox`）。`apply-sandbox-pin.sh` 從節點自己的 `config.toml` 讀出現值再補全 registry，不在 repo 手寫 pause 版本。

曾有 `ensure-sandbox-image` CronJob 在映像被刪後補回它，補的是症狀：實測的那一輪沒走到補救分支（映像是下一個建 sandbox 的 pod 經 mirror 重拉的），且映像不在、上游又不通時它自己的 pod 也建不起 sandbox。兩區節點都驗證 `pinned: true` 後已於 2026-10-01 移除，不要再加回補償型的 CronJob。

既有映像的標籤只有在 CRI 再次參照它時才會依設定補上，所以 `apply` 重啟後會 `crictl pull` 一次——這是 CRI 原生的路徑，標籤補得上就同時證明名稱比對已經對得上。

```bash
scp infra/k8s-node-host/apply-sandbox-pin.sh <account>@<host>:/tmp/
sudo bash /tmp/apply-sandbox-pin.sh preflight   # 唯讀
sudo bash /tmp/apply-sandbox-pin.sh apply       # 備份 → 追加一行 → 重啟 → pull → 驗收
sudo bash /tmp/apply-sandbox-pin.sh verify      # 唯讀
sudo bash /tmp/apply-sandbox-pin.sh rollback    # 還原 apply 前的 config.yaml 並重啟
```

> ⚠ **驗收看 CRI 的 `pinned`，不要看「映像還在不在」**：k3s 重啟會讓 kubelet 的 7 天寬限重新起算，重啟後一週內即使沒有 pinned 也不會被刪，症狀會暫時消失。`verify` 讀的是 `crictl images -o json` 的 `pinned` 欄位。

## kubelet 設定

kubelet 調校（資源保留、驅逐門檻、image GC）以 k3s 官方的 kubelet drop-in 管理（[k3s docs](https://docs.k3s.io/installation/configuration#kubelet-configuration-files)），不寫成 `config.yaml` 的 `kubelet-arg`：

| 檔案 | 內容 |
|------|------|
| `kubelet/<節點>/50-chepb-node.conf` | 階段一：資源保留、記憶體驅逐、image GC（各節點數值不同，理由寫在檔內） |
| `kubelet/60-chepb-disk-eviction.conf` | 階段二：磁碟驅逐門檻（各節點共用） |
| `apply-kubelet-config.sh` | 在節點本機以 root 執行：前置檢查、備份、放檔、移除舊旗標、重啟、驗證、回退 |

### 不能踩的點

- **`--eviction-hard` 旗標會整張換掉 `evictionHard`。** 只寫 `memory.available` 會讓 k3s 預設的 `nodefs／imagefs.available` 門檻一起消失，磁碟滿到 100% 也不會有 `DiskPressure`。[官方說明](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/#hard-eviction-thresholds)：改了任一門檻，其他沒寫的一律歸零。
- **`minimum-image-ttl-duration` 過長會讓 image GC 無法回收**：期間內拉過的映像即使沒有 container 使用也不可回收。
- **drop-in 目錄跟著 data-dir 走**，位置是 `<data-dir>/agent/etc/kubelet.conf.d/`。放錯目錄不會有任何錯誤訊息；腳本以「k3s 每次啟動都會重寫的 `00-k3s-defaults.conf` 在哪裡、且比本次啟動新」反查，不寫死。
- **舊旗標必須從 `config.yaml` 移除。** kubelet 命令列旗標的優先序高於所有 drop-in（[merging order](https://kubernetes.io/docs/tasks/administer-cluster/kubelet-config-file/#kubelet-configuration-merging-order)），留著就是 drop-in 靜默無效。腳本只刪本目錄取代的旗標，刪前比對行數、刪後驗證 YAML 仍可解析；旗標出現在 `config.yaml.d`、systemd unit 等其他寫法時中止交人工。其他旗標（如 CIS 強化旗標）原樣保留。
- **磁碟驅逐門檻要等空間騰出來才能放。** k3s 重啟後每個映像的 `firstDetected` 都是重啟當下，驅逐流程的回收步驟同樣受 `imageMinimumGCAge` 限制，頭幾分鐘回收不到任何 byte，接著就直接逐一驅逐 pod。所以 `apply` 只在 imagefs、nodefs 可用空間高於軟門檻加 5% 時才一併放階段二；不到就只放階段一（此時生效的是 k3s 自己的預設硬門檻），等 image GC 收回空間再跑 `phase2`。

### 套用

重啟 k3s 不會停掉 pod（[k3s docs](https://docs.k3s.io/upgrades/killall)）；停頓的是 API server、controller 與 kubelet，短時間內 kubectl、排程與探針狀態回報暫停，資料平面不受影響。kubelet 起來後會以新的 allocatable 重新准入既有 pod，所以 `preflight` 會印出節點目前的 requests 合計，確認放得下再動手。

```bash
# 將整個目錄送上節點
scp -r infra/k8s-node-host <account>@<host>:/tmp/k8s-node-host

# 在節點上執行；<節點> 為 kubelet/ 下的子目錄名
sudo bash /tmp/k8s-node-host/apply-kubelet-config.sh <節點> preflight   # 唯讀
sudo bash /tmp/k8s-node-host/apply-kubelet-config.sh <節點> apply       # 備份 → 放檔 → 刪旗標 → 重啟 → 驗證
# 若 apply 說階段二暫不放入：等 image GC 回收空間後再檢查並補上
sudo bash /tmp/k8s-node-host/apply-kubelet-config.sh <節點> preflight
sudo bash /tmp/k8s-node-host/apply-kubelet-config.sh <節點> phase2
```

`apply`／`phase2` 結束時會自動 `verify`。人工確認：

```bash
kubectl --context <ctx> get --raw /api/v1/nodes/<node>/proxy/configz \
  | jq '.kubeletconfig | {evictionHard, evictionSoft, evictionSoftGracePeriod, evictionMinimumReclaim,
        evictionMaxPodGracePeriod, imageMinimumGCAge, imageMaximumGCAge, systemReserved, kubeReserved}'
kubectl --context <ctx> get node -o jsonpath='{.items[0].metadata.annotations.k3s\.io/node-args}'   # 不應再有被取代的旗標
```

### 回退

`apply` 前的 `config.yaml` 與 drop-in 目錄備份在節點的 `/root/k3s-kubelet-config-backup/<時間戳>/`：

```bash
sudo bash /tmp/k8s-node-host/apply-kubelet-config.sh <節點> rollback [時間戳]   # 省略時取最新一份
```

只想拿掉磁碟驅逐門檻時，刪除 `<drop-in 目錄>/60-chepb-disk-eviction.conf` 後 `sudo systemctl restart k3s` 即可。

### Swap

[Kubernetes 官方](https://kubernetes.io/docs/concepts/cluster-administration/swap-memory-management/#swap-and-control-plane-nodes)建議 control plane 節點不要設 swap。k3s 預設 `failSwapOn: false`、kubelet 預設 `swapBehavior: NoSwap`，pod 本來就用不到 swap，只有 k3s 與 OS 常駐程式會被換出。有 swap 的單節點 control plane，在 `apply` 之前以 `swapoff` 子命令關閉：只註解 `/etc/fstab` 的 swap 項目、不刪 swap 檔，要回復就取消註解再 `sudo swapon -a`。

`failSwapOn` 刻意維持 k3s 預設的 `false`：改成 `true` 後，一旦 swap 被誤開，kubelet 會直接起不來，整台節點停擺，代價遠大於 swap 本身。

## 資料碟自動擴展

雲端平台擴大資料碟後，VM 內的區塊裝置會直接變大，但檔案系統不會跟著長——可用空間不變，`NodeDataDiskBelowEarlyWarning` 與 `run-golden-eval.sh` 的磁碟檢查（imagefs 可用 <35%）照舊擋著。ext4 與 xfs 都支援**掛載中線上擴充**，不需卸載、不停 k3s、不停 pod；這一步不該靠人記得做。

做法是原生的兩層觸發，同一支冪等腳本：

| 層 | 機制 | 說明 |
|---|---|---|
| 事件 | `99-chepb-grow-fs.rules` | virtio 區塊裝置被擴大時核心送 `RESIZE=1` 的 change uevent（[patch](https://lkml.iu.edu/hypermail/linux/kernel/1302.2/02900.html)），經 `SYSTEMD_WANTS` 交給 systemd 跑一次；不用 `RUN+=`，resize 不拖住 udev 事件佇列 |
| 保底 | `chepb-grow-fs.timer` | 開機後 2 分鐘、之後每 15 分鐘跑一次，事件漏掉時補上 |
| 動作 | `chepb-grow-fs` | 掃描所有已掛載的 `/dev/` 開頭 ext4／xfs，裝置比檔案系統大 256MiB 以上才 `resize2fs`／`xfs_growfs`，否則什麼都不做 |

- **不寫死掛載點或裝置名**：每個裝置各比一次，bind mount（含 `/dev/vdb[/子路徑]` 這種 `findmnt` 寫法）只算一次。
- **只處理裝置變大**：分割區要先由 `growpart` 長大，腳本不動分割表；根碟由 cloud-init 開機時處理，裝置沒變大就是 no-op。
- 結果在 `journalctl -u chepb-grow-fs.service`；`chepb-grow-fs --check` 唯讀列出每個檔案系統的裝置／檔案系統大小。

```bash
scp -r infra/k8s-node-host <account>@<host>:/tmp/k8s-node-host
sudo bash /tmp/k8s-node-host/apply-data-disk-grow.sh preflight   # 唯讀
sudo bash /tmp/k8s-node-host/apply-data-disk-grow.sh apply       # 放檔 → 啟用 timer → 立即跑一次
sudo bash /tmp/k8s-node-host/apply-data-disk-grow.sh verify      # 唯讀
sudo bash /tmp/k8s-node-host/apply-data-disk-grow.sh remove      # 停用並移除，不動檔案系統
```

換掉 `local-path-provisioner` 改用支援 `allowVolumeExpansion` 的 CSI（Longhorn、TopoLVM 等）是另一條路，解的是 PVC 層級擴充；本節處理的是節點資料碟本身，兩者不互相取代。

## 擴充資料碟（裝置沒變大時才需要；整叢集停機）

先比對 `lsblk -b` 的裝置大小與 `tune2fs -l <裝置>` 的 Block count × Block size：**裝置已經變大、檔案系統沒跟上，用上一節的線上擴充即可，不需要停機**（2026-10-06 正式區 200GiB → 400GiB 實測）。

以下只適用於雲端平台要求擴充前必須先卸離磁碟、VM 內裝置沒有變大的情況，那就是**整叢集停機**。

> ⚠ `k3s-killall.sh` 預設 `K3S_DATA_DIR=/var/lib/rancher/k3s`，靠 `${K3S_DATA_DIR}/data/*/bin/containerd-shim` 找要殺的 shim（[install.sh](https://github.com/k3s-io/k3s/blob/master/install.sh)）。data-dir 被改到資料碟時，不帶該變數會一個 shim 都找不到，DaemonSet 的 container 全部留著、資料碟卸不掉。**一定要帶 `K3S_DATA_DIR`。**

```bash
# 在 kubectl 端
kubectl --context <ctx> drain <node> --ignore-daemonsets --delete-emptydir-data --disable-eviction
#   --disable-eviction：單節點上 PDB 永遠擋住 eviction，改用直接刪除

# 在節點上
sudo systemctl stop k3s
sudo env K3S_DATA_DIR=<data-dir> /usr/local/bin/k3s-killall.sh
sudo fuser -vm <mount-point>         # 應無任何行程；有就先處理，不要 umount -l
sudo umount <mount-point>

# 雲端控制台：建立磁碟快照 → 卸離 → 擴充容量 → 連結回同一台（確認裝置名不變）

sudo e2fsck -f <device>              # resize2fs 對未掛載的 ext4 要求先檢查
sudo resize2fs <device>              # 無分割區時直接長到整顆
sudo mount <mount-point>             # 走 fstab
sudo systemctl start k3s

# 在 kubectl 端
kubectl --context <ctx> uncordon <node>
```
