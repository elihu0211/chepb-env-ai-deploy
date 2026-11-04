#!/usr/bin/env bash
# 手動 promote 到正式區之前，唯讀確認「staging 現在跑的就是 deploy/staging，而且真的起來了」。
#
# 為什麼需要：2026-10-07 一個啟動即 ImportError 的映像先推到 staging、再被 promote 到正式區，
# 新 pod 各自 CrashLoopBackOff。backend 是 maxUnavailable: 0 的滾動更新，舊 pod 一直在服務，
# 所以沒有任何服務層訊號；ArgoCD 只會停在 Progressing（progressDeadlineSeconds: 3600，
# 一小時後才變 Degraded），且 argocd-notifications 沒有送出管道。按 promote 的人沒有訊號可看。
#
# 用法：
#   scripts/ops/check-staging-ready.sh ssh <ssh-host>        # staging 只能 SSH 進主機時（遠端用 sudo -n kubectl）
#   scripts/ops/check-staging-ready.sh context <kubectl-ctx> # kubeconfig 內有 staging context 時
#
# 檢查項目（全部通過才 exit 0）：
#   1. ArgoCD Application chepb-apps-staging 為 Synced 且 Healthy
#   2. ArgoCD 同步的 revision 與 deploy/staging tag 指向的 commit 之間，staging 會渲染的 manifest
#      沒有差異（revision 不同但 manifest 相同算通過：scripts／docs 這類不影響 staging 的 MR 也會
#      移動 deploy/staging，ArgoCD 在 manifest 沒變時不會換 revision，逐字比 commit id 會永遠 ✗）
#   3. staging backend Deployment 已全部滾動完成（updated／ready／available 副本數一致）
#   4. backend 現行 pod 無任何容器重啟
#   5. 實際跑的 backend 映像 tag 等於 deploy/staging 那個 commit 裡 staging overlay 釘的 tag
#
# 純唯讀：只下 kubectl get 與 git fetch／show，不改任何東西。
# exit code：0 全部通過；1 至少一項未通過（不要 promote）；2 用法錯誤或連不上 staging。
# kubectl 一律明確指定來源（SSH 主機或 --context），不依賴共用的 current-context。

set -euo pipefail

usage() {
  echo "用法：$0 ssh <ssh-host> | context <kubectl-context>" >&2
  echo "可用 kubectl context：$(kubectl config get-contexts -o name 2>/dev/null | tr '\n' ' ')" >&2
  exit 2
}

[[ $# -eq 2 && -n "$2" ]] || usage
MODE=$1
TARGET=$2

ARGO_NS=argocd
APP=chepb-apps-staging
NS=chepb-staging
DEPLOY=chepb-backend
TAG_REF=deploy/staging
OVERLAY=apps/overlays/staging/kustomization.yaml
IMAGE_NAME=backend
# overlay 渲染會讀到的路徑（overlay 本身、../../base、../../components、../../../components）；
# staging overlay 新增跨目錄引用時要一併補在這裡。
MANIFEST_PATHS=(apps/overlays/staging apps/base apps/components components)

case "$MODE" in
  ssh)
    kc() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$TARGET" sudo -n kubectl "$@"; }
    ;;
  context)
    kc() { kubectl --context "$TARGET" "$@"; }
    ;;
  *) usage ;;
esac

REPO_ROOT=$(git rev-parse --show-toplevel)

app_json=$(kc -n "$ARGO_NS" get application "$APP" -o json) || {
  echo "無法讀取 staging 的 ArgoCD Application（$MODE $TARGET）：連線、權限或 context 有誤。" >&2
  exit 2
}
deploy_json=$(kc -n "$NS" get deploy "$DEPLOY" -o json) || {
  echo "無法讀取 $NS/$DEPLOY。" >&2
  exit 2
}
selector=$(python3 -c '
import json, sys
labels = json.load(sys.stdin)["spec"]["selector"]["matchLabels"]
print(",".join(f"{k}={v}" for k, v in labels.items()))
' <<<"$deploy_json")
pods_json=$(kc -n "$NS" get pods -l "$selector" -o json) || {
  echo "無法列出 $NS 內 $DEPLOY 的 pod。" >&2
  exit 2
}

git -C "$REPO_ROOT" fetch -q origin "refs/tags/${TAG_REF}:refs/tags/${TAG_REF}" --force || {
  echo "無法 fetch tag ${TAG_REF}。" >&2
  exit 2
}
want_commit=$(git -C "$REPO_ROOT" rev-parse "refs/tags/${TAG_REF}^{commit}")
want_tag=$(
  tmp=$(mktemp)
  trap 'rm -f "$tmp"' EXIT
  git -C "$REPO_ROOT" show "${want_commit}:${OVERLAY}" >"$tmp"
  bash "$REPO_ROOT/scripts/ci/get-image-tag.sh" "$tmp" "$IMAGE_NAME"
)

argo_commit=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["status"]["sync"].get("revision", ""))' <<<"$app_json")
# manifest_same：yes＝兩個 commit 之間 staging 渲染路徑無差異；no＝有差異；unknown＝取不到 ArgoCD 那個 commit
if [[ "$argo_commit" == "$want_commit" ]]; then
  manifest_same=yes
elif [[ -n "$argo_commit" ]] && {
  git -C "$REPO_ROOT" cat-file -e "${argo_commit}^{commit}" 2>/dev/null ||
    git -C "$REPO_ROOT" fetch -q origin "$argo_commit" 2>/dev/null
}; then
  if git -C "$REPO_ROOT" diff --quiet "$argo_commit" "$want_commit" -- "${MANIFEST_PATHS[@]}"; then
    manifest_same=yes
  else
    manifest_same=no
  fi
else
  manifest_same=unknown
fi

APP_JSON=$app_json MANIFEST_SAME=$manifest_same DEPLOY_JSON=$deploy_json PODS_JSON=$pods_json \
  WANT_COMMIT=$want_commit WANT_TAG=$want_tag TAG_REF=$TAG_REF python3 - <<'PY'
import json, os, sys

app = json.loads(os.environ["APP_JSON"])
dep = json.loads(os.environ["DEPLOY_JSON"])
pods = json.loads(os.environ["PODS_JSON"])["items"]
want_commit, want_tag, tag_ref = os.environ["WANT_COMMIT"], os.environ["WANT_TAG"], os.environ["TAG_REF"]
manifest_same = os.environ["MANIFEST_SAME"]

results: list[tuple[bool, str]] = []


def check(ok: bool, text: str) -> None:
    results.append((ok, text))


health = app["status"]["health"]["status"]
sync = app["status"]["sync"]["status"]
check(sync == "Synced" and health == "Healthy", f"ArgoCD：sync={sync}、health={health}（需 Synced＋Healthy）")

got_commit = app["status"]["sync"].get("revision", "")
rev_note = {
    "yes": "staging 渲染的 manifest 無差異" if got_commit != want_commit else "相同",
    "no": "staging 渲染的 manifest 有差異，ArgoCD 尚未同步到",
    "unknown": "取不到 ArgoCD 那個 commit，無法比對",
}[manifest_same]
check(manifest_same == "yes", f"ArgoCD revision {got_commit[:12] or '(空)'} 對 {tag_ref} → {want_commit[:12]}（{rev_note}）")

spec, st = dep["spec"]["replicas"], dep["status"]
rolled = (
    st.get("observedGeneration", 0) >= dep["metadata"]["generation"]
    and st.get("updatedReplicas", 0) == spec
    and st.get("readyReplicas", 0) == spec
    and st.get("availableReplicas", 0) == spec
    and not st.get("unavailableReplicas", 0)
)
check(
    rolled,
    f"Deployment 滾動：期望 {spec}、updated {st.get('updatedReplicas', 0)}、ready {st.get('readyReplicas', 0)}、"
    f"available {st.get('availableReplicas', 0)}、unavailable {st.get('unavailableReplicas', 0)}",
)

restarts = {
    p["metadata"]["name"]: sum(c.get("restartCount", 0) for c in p["status"].get("containerStatuses", []))
    for p in pods
}
bad = {name: n for name, n in restarts.items() if n}
check(not bad and bool(restarts), f"現行 pod {len(restarts)} 個，重啟：{bad or '無'}")

images = {c["image"] for c in dep["spec"]["template"]["spec"]["containers"] if c["name"] == "backend"}
running = sorted(i.rsplit(":", 1)[-1] for i in images)
check(running == [want_tag], f"backend 映像 tag {running} 對 {tag_ref} 的 overlay → {want_tag}")

for ok, text in results:
    print(("✓ " if ok else "✗ ") + text)
passed = all(ok for ok, _ in results)
print("\nstaging 已就緒，可以 promote。" if passed else "\nstaging 尚未就緒：不要 promote，先查上面 ✗ 的項目。")
sys.exit(0 if passed else 1)
PY
