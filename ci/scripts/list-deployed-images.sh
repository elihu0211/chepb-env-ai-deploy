#!/usr/bin/env bash
# 抽出「叢集實際會跑的映像」清單，寫到 $1。兩個來源：
#   1. validate-kustomize.sh 渲染出的 rendered/（含 CNPG 的 spec.imageName 與 ImageCatalog 的 image）。
#   2. Argo CD Application 的 Helm chart 來源：由 check-helm-chart-render.py 以各 Application 自己的 values
#      渲染（需要 helm、pyyaml 與連得到 chart repo 的網路）。
# 任一來源渲染失敗或抽不到映像，整支失敗：少掃比掃出問題更該處理。
#
# 排除 backend／frontend／embedding／basemap／parse-worker：這五張是程式碼庫自建、每次建置都由其
# container-scan 掃過才加 tag，這裡重掃只是重複。kc（自建 Keycloak）的 build 時掃描只有一次，之後新揭露的 CVE 要靠這裡每週重掃，所以保留（D26）。
#
# 自測：bash ci/scripts/list-deployed-images.sh --selftest
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SELF_BUILT='/chepb-env-ai/(backend|frontend|embedding|basemap|parse-worker)(:|@|$)'

extract() { # extract <目錄...>：印出去重排序後的映像清單；一張都沒有時回非零
  grep -rhoE '^[[:space:]-]*(image|imageName):[[:space:]]*"?[^"[:space:]]+' "$@" \
    | sed -E 's/^[[:space:]-]*(image|imageName):[[:space:]]*"?//' \
    | grep -vE "$SELF_BUILT" \
    | sort -u
}

collect() { # collect <rendered 目錄> <清單根目錄> <輸出檔>
  local helm_out rc=0
  helm_out="$(mktemp -d)"
  if ! python3 "$HERE/check-helm-chart-render.py" "$2" --out "$helm_out"; then
    echo "Helm chart 渲染失敗" >&2
    rc=2
  elif ! extract "$helm_out" >/dev/null; then
    echo "Helm chart 的渲染結果沒有抽到任何映像" >&2
    rc=2
  elif ! extract "$1" >/dev/null; then
    echo "$1 沒有抽到任何映像——結構可能變了" >&2
    rc=2
  else
    extract "$1" "$helm_out" >"$3" || rc=$?
  fi
  rm -rf "$helm_out"
  return "$rc"
}

if [ "${1:-}" = "--selftest" ]; then
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  mkdir -p "$tmp/r" "$tmp/bin" "$tmp/root/clusters/staging" "$tmp/root/clusters/prod"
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
  # 兩區各一個同名 chart 的 Application；假 helm 依 --namespace 印出不同映像。
  for env in staging prod; do
    cat >"$tmp/root/clusters/$env/application-x.yaml" <<YAML
kind: Application
metadata:
  name: x
spec:
  destination:
    namespace: $env
  sources:
    - repoURL: https://charts.example
      chart: c
      targetRevision: "1.0.0"
YAML
  done
  cat >"$tmp/bin/helm" <<'FAKE'
#!/bin/sh
while [ $# -gt 0 ]; do [ "$1" = "--namespace" ] && ns="$2"; shift; done
printf '          image: "chart/%s:1"\n          image: chart/shared:1\n' "$ns"
FAKE
  chmod +x "$tmp/bin/helm"
  PATH="$tmp/bin:$PATH" collect "$tmp/r" "$tmp/root" "$tmp/out" >/dev/null
  got="$(cat "$tmp/out")"
  want="$(printf '%s\n' chart/prod:1 chart/shared:1 chart/staging:1 ghcr.io/cloudnative-pg/postgresql:18.6 \
    ghcr.io/kmenv/chepb-env-ai/kc:26.7.0@sha256:bb valkey/valkey:9.1.0@sha256:cc | sort)"
  if [ "$got" != "$want" ]; then
    echo "selftest FAIL：期望（兩區 chart 映像納入、自建五張排除、kc 保留、imageName 納入、去重）：" >&2
    echo "$want" >&2
    echo "實際：" >&2
    echo "$got" >&2
    exit 1
  fi
  expect_fail() { # expect_fail <描述> <假 helm 的內容>
    printf '#!/bin/sh\n%s\n' "$2" >"$tmp/bin/helm"
    if PATH="$tmp/bin:$PATH" collect "$tmp/r" "$tmp/root" "$tmp/out" >/dev/null 2>&1; then
      echo "selftest FAIL：$1 應該失敗" >&2
      exit 1
    fi
  }
  expect_fail "chart 渲染失敗" 'exit 1'
  expect_fail "chart 沒有任何映像" 'echo "kind: ConfigMap"'
  echo "[list-deployed-images] selftest OK"
  exit 0
fi

out="${1:?usage: list-deployed-images.sh <output-file> | --selftest}"
rendered="${RENDER_OUT:-rendered}"

collect "$rendered" . "$out"
echo "待掃映像 $(wc -l <"$out") 張："
cat "$out"
