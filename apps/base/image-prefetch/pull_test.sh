#!/bin/sh
# pull.sh：已在節點上的不拉、別人正在下的不搶、中斷後再拉、登錄拒絕立刻停、認證不進輸出。
set -eu

root=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
script=$root/pull.sh
auth='dGVzdDp0b2tlbg=='
fail=0
digest=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa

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
  mkdir -p "$work/state"
  printf '%s\n' 0 > "$work/state/reads"
  : > "$work/state/pulls"
  if [ "$mode" = present ]; then
    printf '%s\n' "ghcr.io/example/app:one" > "$work/state/present"
  fi
  cat > "$work/k3s" << EOF
#!/bin/sh
set -eu
state="$work/state"
cmd=
for a in "\$@"; do cmd="\$cmd \$a"; done
case "\$cmd" in
  *" content active"*)
    n=\$(( \$(cat "\$state/reads") + 1 ))
    printf '%s\n' "\$n" > "\$state/reads"
    if [ "$mode" = moving ]; then
      echo "layer-sha256:$digest \${n}.0MB 1s"
      if [ "\$n" -ge 3 ]; then
        printf '%s\n' "ghcr.io/example/app:one" > "\$state/present"
      fi
    elif [ "$mode" = frozen ]; then
      echo "layer-sha256:$digest 10.0MB 9m"
    fi
    ;;
  *" images ls"*)
    if [ -f "\$state/present" ]; then
      cat "\$state/present"
    fi
    ;;
  *" images pull"*)
    printf 'x\n' >> "\$state/pulls"
    case "$mode" in
      refused)
        echo "http: unauthorized" >&2
        exit 1
        ;;
      interrupt)
        pulls=\$(wc -l < "\$state/pulls" | tr -d ' ')
        if [ "\$pulls" -lt 2 ]; then
          echo "connection reset by peer" >&2
          exit 1
        fi
        ;;
    esac
    printf '%s\n' "ghcr.io/example/app:one" > "\$state/present"
    ;;
  *)
    echo "unexpected \$cmd" >&2
    exit 9
    ;;
esac
EOF
  chmod 755 "$work/k3s"
  printf '%s\n' "{\"auths\":{\"ghcr.io\":{\"username\":\"user\",\"auth\":\"$auth\"}}}" > "$work/config.json"

  set +e
  out=$(
    K3S="$work/k3s" \
      DOCKER_CONFIG="$work/config.json" \
      HOSTS_DIR="$work/hosts" \
      POLL_WAIT=0 \
      STALL_LIMIT=0 \
      IMAGE_KC=ghcr.io/example/app:one \
      IMAGE_FRONTEND=ghcr.io/example/app:one \
      IMAGE_BASEMAP=ghcr.io/example/app:one \
      IMAGE_BACKEND=ghcr.io/example/app:one \
      IMAGE_PARSE_WORKER=ghcr.io/example/app:one \
      IMAGE_EMBEDDING=ghcr.io/example/app:one \
      sh "$script" 2>&1
  )
  rc=$?
  set -e
  pulls=$(wc -l < "$work/state/pulls" | tr -d ' ')
  mode_bits=$(ls -l "$work/hosts/ghcr.io/hosts.toml" | awk '{print $1}')
  case "$mode_bits" in
    -rw-------*) ;;
    *)
      echo "FAIL $name hosts mode $mode_bits" >&2
      fail=1
      ;;
  esac
  if printf '%s' "$out" | grep -F -q -- "$auth"; then
    echo "FAIL $name auth leaked" >&2
    fail=1
  fi
  if ! grep -F -q -- "Basic $auth" "$work/hosts/ghcr.io/hosts.toml"; then
    echo "FAIL $name hosts missing auth" >&2
    fail=1
  fi
  rm -rf "$work"
  eval "$3=\$rc"
  eval "$4=\$pulls"
}

rc= pulls=
run_case present present rc pulls
assert "$rc" 0 "present exit"
assert "$pulls" 0 "present should not pull"

run_case missing missing rc pulls
assert "$rc" 0 "missing exit"
assert "$pulls" 1 "missing pulls once"

run_case interrupt interrupt rc pulls
assert "$rc" 0 "interrupt exit"
assert "$pulls" 2 "interrupt resumes"

run_case refused refused rc pulls
assert "$rc" 1 "refused exit"
assert "$pulls" 1 "refused does not retry"

run_case moving moving rc pulls
assert "$rc" 0 "moving exit"
assert "$pulls" 0 "moving pull is left alone"

run_case frozen frozen rc pulls
assert "$rc" 0 "frozen exit"
assert "$pulls" 1 "frozen writer is taken over"

if [ "$fail" -ne 0 ]; then
  exit 1
fi
echo "pull.sh tests ok"
