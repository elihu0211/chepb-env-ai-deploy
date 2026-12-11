#!/bin/sh
# wait.sh：六張都在狀態裡就結束；登錄拒絕立刻停；還沒好就再問。
set -eu

root=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
script=$root/wait.sh
fail=0

assert() {
  if [ "$1" = "$2" ]; then
    return 0
  fi
  echo "FAIL $3 (got $1 want $2)" >&2
  fail=1
}

run_case() {
  name=$1
  mode=$2
  work=$(mktemp -d)
  printf '%s\n' chepb-staging > "$work/ns"
  cat > "$work/kubectl" << EOF
#!/bin/sh
set -eu
case "\$*" in
  *".data.error"*)
    if [ "$mode" = refused ]; then
      echo ghcr\ auth\ missing
    fi
    ;;
  *".data.ready"*)
    if [ "$mode" = ready ]; then
      printf '%s\n' "ghcr.io/example/app:one" "ghcr.io/example/app:two" "ghcr.io/example/app:three" "ghcr.io/example/app:four" "ghcr.io/example/app:five" "ghcr.io/example/app:six"
    fi
    ;;
esac
EOF
  chmod 755 "$work/kubectl"
  PATH="$work:$PATH" \
    NS_FILE="$work/ns" \
    POLL_WAIT=0 \
    IMAGE_KC=ghcr.io/example/app:one \
    IMAGE_FRONTEND=ghcr.io/example/app:two \
    IMAGE_BASEMAP=ghcr.io/example/app:three \
    IMAGE_BACKEND=ghcr.io/example/app:four \
    IMAGE_PARSE_WORKER=ghcr.io/example/app:five \
    IMAGE_EMBEDDING=ghcr.io/example/app:six \
    sh "$script" >"$work/out" 2>"$work/err" &
  pid=$!
  if [ "$mode" = waiting ]; then
    i=0
    while [ "$i" -lt 20 ] && ! grep -q '^wait$' "$work/err"; do
      sleep 0.1
      i=$((i + 1))
    done
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
    if ! grep -q '^wait$' "$work/err"; then
      echo "FAIL $name did not wait" >&2
      echo "stderr: $(cat "$work/err")" >&2
      fail=1
    fi
    rm -rf "$work"
    return 0
  fi
  set +e
  wait "$pid"
  code=$?
  set -e
  assert "$code" "$3" "$name exit"
  rm -rf "$work"
}

run_case ready ready 0
run_case refused refused 1
run_case waiting waiting 0

if [ "$fail" = 0 ]; then
  echo "wait.sh tests ok"
else
  exit 1
fi
