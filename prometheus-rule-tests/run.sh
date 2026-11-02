#!/bin/sh
# Run `promtool check rules` on every PrometheusRule CR under infra/k8s, and
# `promtool test rules` on every *.test.yaml in this directory.
#
# promtool only understands plain rule files (top-level `groups:`), so each
# PrometheusRule's `.spec` is extracted by infra/delivery/scripts/extract-prometheus-rules.py
# under its original basename; *.test.yaml files here reference rule files by
# that basename.
#
# Local:  uv run --no-project --with pyyaml sh infra/prometheus-rule-tests/run.sh
#         (needs promtool: brew install prometheus)
# CI:     sh infra/prometheus-rule-tests/run.sh --prebuilt prometheus-rules
#         The promtool-rules job runs in the prom/prometheus image (busybox sh,
#         no python), so extraction happens earlier in validate-kustomize and is
#         handed over as an artifact. POSIX sh on purpose — no bash in that image.
set -eu

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

if [ "${1:-}" = "--prebuilt" ]; then
  WORK="${2:?--prebuilt needs a directory}"
else
  WORK="$(mktemp -d)"
  trap 'rm -rf "$WORK"' EXIT
  python3 "$ROOT/infra/delivery/scripts/extract-prometheus-rules.py" "$WORK"
fi

cd "$WORK"
rules=""
tests=""
for f in ./*.yaml; do
  [ -e "$f" ] || continue
  case "$f" in
    *.test.yaml) tests="$tests $f" ;;
    *) rules="$rules $f" ;;
  esac
done

# An empty directory would make both commands vacuous; fail instead.
[ -n "$rules" ] || { echo "ERROR: no rule files in $WORK" >&2; exit 1; }
[ -n "$tests" ] || { echo "ERROR: no *.test.yaml in $WORK" >&2; exit 1; }

# shellcheck disable=SC2086 # word splitting is intended; basenames have no spaces
promtool check rules $rules
# shellcheck disable=SC2086
promtool test rules $tests
