#!/usr/bin/env bash
# 回退用：把自管的 langfuse-ch 的資料複製回 chart 內建的 langfuse-clickhouse（D31 的反向）。
#
# 什麼時候用：切換到 langfuse-ch 之後要 revert（chart 重新部署舊的 ClickHouse，接回保留的舊 PVC，
# 資料停在切換前）。先跑這支，把切換後新儲存收到的資料補回舊的，再讓 Langfuse 改連舊的。
# Valkey 不複製，回退後佇列從空的開始。
#
# 用法（寫入舊 ClickHouse，必須明確帶 --yes）：
#   ./scripts/ops/run-langfuse-ch-reverse-copy.sh staging --yes
#   ./scripts/ops/run-langfuse-ch-reverse-copy.sh prod --yes
#
# 需求：
#   - 舊的 langfuse-clickhouse 已經在跑（revert 後 Argo 重建完成）；兩邊密碼相同，同一個 Secret 鍵。
#   - kubeconfig 內有目標叢集的 context：prod＝twcc-prod、staging＝envcite-staging（本機名稱不同時設
#     KUBE_CONTEXT）。kubectl 一律帶 --context，不依賴共用的 current-context。
#   - 對目標 namespace 具有 create/delete Job 權限。
#
# 沒有 owner 的手動 Job，帶 TTL 與 activeDeadlineSeconds（docs/one-off-jobs.md）。

set -euo pipefail

ENV="${1:-}"
CONFIRM="${2:-}"
if [[ -z "$ENV" || "$CONFIRM" != "--yes" ]]; then
  echo "Usage: $0 <prod|staging> --yes   （會寫入舊的 langfuse-clickhouse）" >&2
  exit 2
fi

case "$ENV" in
  prod)    NAMESPACE="langfuse-prod"; CTX="twcc-prod" ;;
  staging) NAMESPACE="langfuse";      CTX="envcite-staging" ;;
  *) echo "ERROR: ENV must be 'prod' or 'staging', got: $ENV" >&2; exit 2 ;;
esac

CTX="${KUBE_CONTEXT:-$CTX}"
K() { kubectl --context "$CTX" "$@"; }
JOB=langfuse-ch-reverse-copy

# 映像與腳本都取叢集上現行的，不寫死：版本由 Renovate 更新，腳本的 ConfigMap 名稱帶內容雜湊。
IMAGE="$(K -n "$NAMESPACE" get statefulset langfuse-ch -o jsonpath='{.spec.template.spec.containers[0].image}')"
SCRIPT_CM="$(K -n "$NAMESPACE" get configmap -o name | sed 's|^configmap/||' | grep '^langfuse-ch-copy-script-' | head -n 1 || true)"
if [[ -z "$IMAGE" || -z "$SCRIPT_CM" ]]; then
  echo "ERROR: 找不到 $NAMESPACE 的 statefulset/langfuse-ch 或 langfuse-ch-copy-script ConfigMap（已被清理？）" >&2
  exit 1
fi

echo "==> reverse-copy: env=$ENV context=$CTX namespace=$NAMESPACE langfuse-ch → langfuse-clickhouse"
echo "    image=$IMAGE script=$SCRIPT_CM"

K -n "$NAMESPACE" delete job "$JOB" --ignore-not-found

K -n "$NAMESPACE" create -f - <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: $JOB
spec:
  activeDeadlineSeconds: 10800
  ttlSecondsAfterFinished: 86400
  backoffLimit: 0
  template:
    metadata:
      labels:
        app: $JOB
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 1001
        runAsGroup: 1001
        seccompProfile:
          type: RuntimeDefault
      containers:
      - name: copy
        image: $IMAGE
        command: ["/bin/bash", "/scripts/copy.sh"]
        securityContext:
          allowPrivilegeEscalation: false
          readOnlyRootFilesystem: true
          capabilities:
            drop: ["ALL"]
        env:
        - {name: HOME, value: /tmp}
        - {name: SRC_HOST, value: langfuse-ch}
        - {name: DST_HOST, value: langfuse-clickhouse}
        - {name: STRICT, value: "true"}
        - name: CLICKHOUSE_PASSWORD
          valueFrom:
            secretKeyRef: {name: langfuse-secrets, key: LANGFUSE_CLICKHOUSE_PASSWORD}
        resources:
          requests: {cpu: 50m, memory: 128Mi}
          limits: {memory: 512Mi}
        volumeMounts:
        - {name: scripts, mountPath: /scripts, readOnly: true}
        - {name: tmp, mountPath: /tmp}
      volumes:
      - name: scripts
        configMap: {name: $SCRIPT_CM}
      - name: tmp
        emptyDir: {sizeLimit: 10Mi}
EOF

echo "==> Job started. 監看 logs："
echo "    kubectl --context $CTX logs -n $NAMESPACE -l app=$JOB -f"

K -n "$NAMESPACE" wait --for=condition=complete --timeout=10800s "job/$JOB"
echo "==> reverse-copy 完成（Job 保留一天供查 log，之後由 TTL 清除）。"
