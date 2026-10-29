# CI runner host

CI runner 主機層的持久服務設定：與 GitLab Runner、Docker 同一層級，**不是** CI pipeline 的一部分，不會被任何 `.gitlab-ci.yml` job 執行。檔案在主機上手動套用（初始化新主機或重建時），納入版控是為了可重現、可 review。

[← infra](../README.md)

GitLab Runner 的 `config.toml` 牽涉密鑰，不在此管理；此處只收與本專案建置流程直接相關、可安全公開的部分。

| 檔案 | 內容 |
|------|------|
| `docker-compose.registry-mirrors.yml` | 上游 registry（docker.io、registry.gitlab.com、ghcr.io、quay.io，埠 5000／5001／5002／5003）的本機 pull-through cache，與 GitLab Runner 共用 job cache 用的 S3 相容服務（SeaweedFS）。多支 pipeline 平行建置時，並行請求共用同一次上游拉取，不重複下載 |
| `ci-docker-prune.sh`、`systemd/ci-docker-prune.*` | 每 3 小時回收映像、build cache 與 runner 建立的 volume |

```bash
docker compose -f docker-compose.registry-mirrors.yml up -d
```

叢集節點也使用這組 cache，見 [`../k8s-node-host/`](../k8s-node-host/README.md)。

## 磁碟政策

Runner 與 Docker 引擎跑在 Windows 主機的 WSL（`Ubuntu-24.04`）內，服務與 `config.toml` 都在 WSL 裡（`/etc/gitlab-runner/config.toml`）。**真正會被塞滿的是 WSL 的 `ext4.vhdx`，不是 C 槽**：`.wslconfig` 的 `defaultVhdSize` 把它鎖在固定上限，C 槽剩多少都救不了它。

```bash
# 套用（在 WSL 內，root）
install -m 755 ci-docker-prune.sh /usr/local/bin/
install -m 644 systemd/*.service systemd/*.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now ci-docker-prune.timer
```

| 層 | 做法 | 為什麼 |
|----|------|--------|
| 來源 | Runner 兩段 `[runners.docker]` 設 `disable_cache = true`、不掛 `volumes = ["/cache"]` | 兩個 runner 都已用 S3 相容服務（SeaweedFS，2026-10-13 起取代 MinIO）共用 cache。本機 `/cache` 是每個 slot 各存一份的重複副本，12 個 slot × 約 12 GB 曾佔到 141 GB，且隨 lockfile 變動累積新 cache key，沒有上限。本機副本移除後它是唯一的 cache 存放處，其 `runner-cache` bucket 由 `runner-cache-init` 設 14 天 TTL（`weed shell` 的 `fs.configure` 可查），上限由它承擔。代價：每個 job 改為從 cache 服務下載，實測 restore 約多 13 秒（本機鏡像命中時顯示 `cache.zip is up to date` 而略過下載） |
| 週期回收 | `ci-docker-prune.sh`：`docker system prune`＋官方 `clear-docker-cache prune-volumes` | 官方腳本預設只動帶 `com.gitlab.gitlab-runner.managed=true` label 的物件 |
| 積極清理 | `ci-docker-prune.sh`：C 槽**或** `/var/lib/docker` 剩餘 < 30 GB 時拿掉 24 小時保留窗口 | 原本只看 C 槽，WSL 滿了完全不觸發 |

**不要**用 `docker volume prune -a` 或不帶 label 篩選的 volume 清理：RAGFlow、registry cache 的具名 volume 在容器暫時停止時（重開機、重啟）也是「沒人用」，會被一併刪掉。

### 症狀與恢復

磁碟滿的症狀不是單一錯誤：`No space left on device`（build、postgres service `DiskFull`）、`test-*` 連不上測試資料庫、`promtool` 之類短命 job 無輸出就以非零結束。先看 `df -h /var/lib/docker`，再用 `docker system df -v` 找最大的 volume。

放大上限：`wsl --manage Ubuntu-24.04 --resize <size>`，需要先 `wsl --shutdown`，會讓 RAGFlow 與 CI 一起停，要排維護時段。
