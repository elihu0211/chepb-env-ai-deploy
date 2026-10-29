#!/bin/sh
# CI 引擎的磁碟回收，由 systemd timer（ci-docker-prune.timer，每 3 小時）驅動。
#
# 2026-08-21/22 事故根因：CI 建置產生的映像與 build cache 無上限成長，把共用主機的
# C 槽塞到零位元組，整台 OS 卡死。2026-10-01 同類事故第二次：這次滿的是 WSL 虛擬磁碟
# （.wslconfig defaultVhdSize 把 ext4.vhdx 鎖在 250GB，C 槽還有 420GB 空），而本腳本的
# 「積極清理」安全網只看 C 槽，所以永遠不觸發；且 docker system prune 不碰具名 volume，
# runner 的 per-slot /cache volume 無人回收。
#
# 因此：
#   - 安全網同時看 C 槽與 docker 資料檔案系統，任一低於門檻就觸發。
#   - runner 建立的 volume 用官方 clear-docker-cache（預設以 label
#     com.gitlab.gitlab-runner.managed=true 限定範圍）回收；RAGFlow／registry
#     cache 的 volume 沒有這個 label，容器暫時停止時也不會被當成垃圾。
#     不要改用 docker volume prune -a：那會刪掉所有「暫時沒人用」的具名 volume。
set -eu
LOG_DIR=/var/log/ci-docker-prune
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/prune-$(date +%Y%m%d-%H%M%S).log"
CLEAR_DOCKER_CACHE=/usr/share/gitlab-runner/clear-docker-cache
MIN_FREE_BYTES=32212254720 # 30GB

free_of() { df -B1 --output=avail "$1" 2>/dev/null | tail -1 | tr -d ' '; }
gb() { echo "$(( ${1:-0} / 1073741824 ))"; }
low() { [ -n "$1" ] && [ "$1" -lt "$MIN_FREE_BYTES" ]; }
report() {
  echo "free: C=$(gb "$(free_of /mnt/c)")GB docker=$(gb "$(free_of /var/lib/docker)")GB"
}
gc_runner_volumes() {
  echo "=== clear-docker-cache prune-volumes $(date -Is) ==="
  "$CLEAR_DOCKER_CACHE" prune-volumes
}

{
  echo "=== docker system prune $(date -Is) ==="
  docker system prune -af --filter "until=24h"
  echo "=== docker builder prune $(date -Is) ==="
  docker builder prune -af --filter "until=24h"
  gc_runner_volumes
  report
  # 安全網：24 小時窗口不夠時（重建置日），拿掉保留窗口把沒在用的全清掉。
  if low "$(free_of /mnt/c)" || low "$(free_of /var/lib/docker)"; then
    echo "Free space still below 30GB threshold - running aggressive prune (no age filter)"
    docker system prune -af
    docker builder prune -af
    gc_runner_volumes
    report
  fi
} >> "$LOG" 2>&1

ls -1t "$LOG_DIR"/prune-*.log 2>/dev/null | tail -n +31 | xargs -r rm -f
