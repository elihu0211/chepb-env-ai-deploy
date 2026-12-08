#!/usr/bin/env bash
# 從 validate-kustomize.sh 渲染出的 rendered/ 抽出「叢集實際會跑的映像」清單，寫到 $1。
#
# 排除 backend／frontend／embedding／basemap／parse-worker：這五張是程式碼庫自建、每次建置都由其
# container-scan 掃過才加 tag，這裡重掃只是重複。kc（自建 Keycloak）的 build 時掃描只有一次，之後新揭露的 CVE 要靠這裡每週重掃，所以保留（D26）。
#
# 只涵蓋 kustomize 能渲染出的 workload（含 CNPG 的 spec.imageName 與 ImageCatalog 的 image）；Helm chart 直接部署的
# 元件（不經 kustomize 渲染）不在清單內，是已知範圍限制。
#
# 自測：bash ci/scripts/list-deployed-images.sh --selftest
set -euo pipefail

SELF_BUILT='/chepb-env-ai/(backend|frontend|embedding|basemap|parse-worker)(:|@|$)'

extract() { # extract <rendered 目錄>：印出去重排序後的映像清單
  grep -rhoE '^[[:space:]-]*(image|imageName):[[:space:]]*"?[^"[:space:]]+' "$1" \
    | sed -E 's/^[[:space:]-]*(image|imageName):[[:space:]]*"?//' \
    | grep -vE "$SELF_BUILT" \
    | sort -u
}

if [ "${1:-}" = "--selftest" ]; then
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  mkdir "$tmp/r"
  cat >"$tmp/r/a.yaml" <<'YAML'
        - name: a
          image: ghcr.io/kmenv/chepb-env-ai/backend:bk-1
        - name: b
          image: "ghcr.io/kmenv/chepb-env-ai/backend"
        - name: c
          image: ghcr.io/kmenv/chepb-env-ai/parse-worker@sha256:aa
        - name: d
          image: ghcr.io/kmenv/chepb-env-ai/kc:26.7.0@sha256:bb
        - name: e
          image: valkey/valkey:9.1.0@sha256:cc
spec:
  imageName: ghcr.io/cloudnative-pg/postgresql:18.6
YAML
  cp "$tmp/r/a.yaml" "$tmp/r/b.yaml"
  got="$(extract "$tmp/r")"
  want="$(printf '%s\n' ghcr.io/cloudnative-pg/postgresql:18.6 ghcr.io/kmenv/chepb-env-ai/kc:26.7.0@sha256:bb valkey/valkey:9.1.0@sha256:cc)"
  if [ "$got" != "$want" ]; then
    echo "selftest FAIL：期望（自建五張排除、kc 保留、imageName 納入、去重）：" >&2
    echo "$want" >&2
    echo "實際：" >&2
    echo "$got" >&2
    exit 1
  fi
  echo "[list-deployed-images] selftest OK"
  exit 0
fi

out="${1:?usage: list-deployed-images.sh <output-file> | --selftest}"
rendered="${RENDER_OUT:-rendered}"

extract "$rendered" >"$out"

[ -s "$out" ] || { echo "沒有抽到任何映像——rendered/ 結構可能變了" >&2; exit 2; }
echo "待掃映像 $(wc -l <"$out") 張："
cat "$out"
