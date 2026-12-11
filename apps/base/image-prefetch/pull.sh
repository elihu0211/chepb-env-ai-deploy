#!/bin/sh
# 一張一張把映像拉進節點的 k3s containerd。被殺掉時未完成的 layer 留在 content
# store，下次用同一個 ref 從中斷的位元組接著下（ctr --local 的 Fetch 在 offset
# 大於 0 時送 HTTP Range；斷線是 Close 不是 Abort）。
# 認證只寫進 mode 600 的 hosts.toml，不進 argv、不印出來。
set -eu

K3S=${K3S:-/k3s}
CTR_ADDRESS=${CTR_ADDRESS:-/run/k3s/containerd/containerd.sock}
DOCKER_CONFIG=${DOCKER_CONFIG:-/secret/config.json}
HOSTS_DIR=${HOSTS_DIR:-/hosts}
# 別人正在下時隔多久看一次；連續多久大小沒變才認定那條寫入已經死掉、改由自己下。
POLL_WAIT=${POLL_WAIT:-20}
STALL_LIMIT=${STALL_LIMIT:-180}

if [ -z "${IMAGE_KC:-}" ] || [ -z "${IMAGE_FRONTEND:-}" ] || [ -z "${IMAGE_BASEMAP:-}" ] \
  || [ -z "${IMAGE_BACKEND:-}" ] || [ -z "${IMAGE_PARSE_WORKER:-}" ] || [ -z "${IMAGE_EMBEDDING:-}" ]; then
  echo "image ref missing" >&2
  exit 1
fi

umask 077
auth=$(tr -d ' \n\t' < "$DOCKER_CONFIG" | sed -n 's/.*"ghcr.io":{\([^}]*\)}.*/\1/p' | sed -n 's/.*"auth":"\([^"]*\)".*/\1/p')
if [ -z "$auth" ]; then
  echo "ghcr auth missing" >&2
  exit 1
fi
mkdir -p "$HOSTS_DIR/ghcr.io"
printf '%s\n' \
  'server = "https://ghcr.io"' \
  '' \
  '[host."https://ghcr.io"]' \
  '  capabilities = ["pull", "resolve"]' \
  '  [host."https://ghcr.io".header]' \
  "  Authorization = \"Basic ${auth}\"" \
  > "$HOSTS_DIR/ghcr.io/hosts.toml"
chmod 600 "$HOSTS_DIR/ghcr.io/hosts.toml"
unset auth

ctr() {
  "$K3S" ctr -a "$CTR_ADDRESS" -n k8s.io "$@"
}

present() {
  ref=$1
  list=$(ctr images ls -q 2>/dev/null) || list=
  printf '%s\n' "$list" | grep -Fx -q -- "$ref" || return 1
}

active_snapshot() {
  out=$(ctr content active 2>/dev/null) || out=
  printf '%s\n' "$out" | sed -n 's/^layer-sha256:[0-9a-f][0-9a-f]*[[:space:]][[:space:]]*\([^[:space:]]*\).*/\1/p' | sort
}

# 0 成功，2 登錄拒絕（不要空轉），1 連線中斷（留著進度、等一下再試）。
pull_one() {
  ref=$1
  err=$(mktemp)
  if ctr images pull --platform linux/amd64 --local --max-concurrent-downloads 1 \
    --hosts-dir "$HOSTS_DIR" "$ref" >/dev/null 2>"$err"; then
    rm -f "$err"
    return 0
  fi
  if grep -E -q 'unauthorized|manifest unknown|denied' "$err"; then
    echo "pull refused: $ref" >&2
    rm -f "$err"
    return 2
  fi
  echo "pull interrupted: $ref" >&2
  rm -f "$err"
  return 1
}

pull_ref() {
  ref=$1
  prev=
  stall=0
  while ! present "$ref"; do
    snap=$(active_snapshot)
    if [ -n "$snap" ] && [ "$snap" != "$prev" ]; then
      echo "wait $ref" >&2
      prev=$snap
      stall=0
      sleep "$POLL_WAIT"
      continue
    fi
    if [ -n "$snap" ]; then
      stall=$((stall + POLL_WAIT))
      if [ "$stall" -lt "$STALL_LIMIT" ]; then
        prev=$snap
        sleep "$POLL_WAIT"
        continue
      fi
    fi
    echo "pull $ref" >&2
    status=0
    pull_one "$ref" || status=$?
    if [ "$status" -eq 0 ]; then
      present "$ref" || exit 1
      break
    fi
    if [ "$status" -eq 2 ]; then
      exit 1
    fi
    prev=
    stall=0
    sleep "$POLL_WAIT"
  done
  echo "ready $ref" >&2
}

pull_ref "$IMAGE_KC"
pull_ref "$IMAGE_FRONTEND"
pull_ref "$IMAGE_BASEMAP"
pull_ref "$IMAGE_BACKEND"
pull_ref "$IMAGE_PARSE_WORKER"
pull_ref "$IMAGE_EMBEDDING"
