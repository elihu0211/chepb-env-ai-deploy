#!/bin/sh
# 等 monitoring 的 chepb-image-puller 把六張映像拉進節點。這個 Pod 不連 ghcr、
# 也不碰節點上的 containerd。這裡被刪掉不會中斷下載。狀態裡六張都在就結束；
# 登錄拒絕立刻停。
set -eu

POLL_WAIT=${POLL_WAIT:-15}
NS_FILE=${NS_FILE:-/var/run/secrets/kubernetes.io/serviceaccount/namespace}

if [ -z "${IMAGE_KC:-}" ] || [ -z "${IMAGE_FRONTEND:-}" ] || [ -z "${IMAGE_BASEMAP:-}" ] \
  || [ -z "${IMAGE_BACKEND:-}" ] || [ -z "${IMAGE_PARSE_WORKER:-}" ] || [ -z "${IMAGE_EMBEDDING:-}" ]; then
  echo "image ref missing" >&2
  exit 1
fi

NS=$(cat "$NS_FILE")

# 映像裡的 kubectl 是 k3s 的 symlink。直接叫 kubectl；k3s kubectl 會多吃一個 kubectl。
# 預設 kubeconfig 指到節點上的 k3s.yaml，Pod 裡沒有，改用掛進來的 ServiceAccount。
umask 077
cat > /tmp/kubeconfig << EOF
apiVersion: v1
kind: Config
clusters:
- name: local
  cluster:
    certificate-authority: /var/run/secrets/kubernetes.io/serviceaccount/ca.crt
    server: https://${KUBERNETES_SERVICE_HOST:-}:${KUBERNETES_SERVICE_PORT:-443}
users:
- name: local
  user:
    tokenFile: /var/run/secrets/kubernetes.io/serviceaccount/token
contexts:
- name: local
  context:
    cluster: local
    user: local
current-context: local
EOF

while true; do
  ready=$(kubectl --kubeconfig /tmp/kubeconfig -n "$NS" get cm chepb-prefetch-status -o go-template='{{.data.ready}}' 2>/dev/null || true)
  err=$(kubectl --kubeconfig /tmp/kubeconfig -n "$NS" get cm chepb-prefetch-status -o go-template='{{.data.error}}' 2>/dev/null || true)
  case "$err" in
    *unauthorized*|*denied*|*refused*|*manifest\ unknown*|*"ghcr auth missing"*)
      echo "pull refused" >&2
      exit 1
      ;;
  esac
  missing=0
  for ref in "$IMAGE_KC" "$IMAGE_FRONTEND" "$IMAGE_BASEMAP" "$IMAGE_BACKEND" "$IMAGE_PARSE_WORKER" "$IMAGE_EMBEDDING"; do
    printf '%s\n' "$ready" | grep -Fx -q -- "$ref" || missing=1
  done
  if [ "$missing" = 0 ]; then
    echo "ready" >&2
    exit 0
  fi
  echo "wait" >&2
  sleep "$POLL_WAIT"
done
