#!/usr/bin/env bash
# 驗證 litellm-config.yaml：
#   1. routing_strategy 是 LiteLLM 官方有效值（防升版後字串改名導致 CrashLoop）
#   2. 回應快取沒有被加回來（見下方 check_no_response_cache）
set -euo pipefail

CONFIG="infra/k8s/apps/base/litellm/litellm-config.yaml"

# ── 回應快取守門 ──────────────────────────────────────────────────────────────
# 2026-09-10 移除，理由與量測見 CONFIG 內該處註解（正式區命中計數器在 Prometheus 保留期內
# 從未產生序列＝一次都沒命中過；而它讓 generate 節點的第 3 次 attempt 變成 43 毫秒的快取
# 重播，宣告三次嘗試實際只有兩次）。這條檢查存在的理由是：那段註解只寫在它自己所管轄的
# 檔案裡，等於自我批准，不會有任何東西阻止下一個人把 cache: true 加回去。
check_no_response_cache() {
  python3 - "$CONFIG" <<'PYEOF'
import sys, yaml

cfg = yaml.safe_load(open(sys.argv[1])) or {}
ls = cfg.get("litellm_settings") or {}
offenders = [k for k in ("cache", "cache_params") if k in ls]
if offenders:
    print(
        "ERROR: litellm_settings 又出現回應快取設定：" + ", ".join(offenders) + "\n"
        "       這是 2026-09-10 刻意移除的，理由與量測見該檔案內的註解。\n"
        "       要恢復請先拿出「命中率不為零」與「不會把壞回應釘住整個 TTL」的量測，\n"
        "       並在 MR 說明裡引用。",
        file=sys.stderr,
    )
    raise SystemExit(1)
print("OK: 未設定回應快取")
PYEOF
}

check_no_response_cache

VALID_STRATEGIES=(
  "simple-shuffle"
  "least-busy"
  "latency-based-routing"
  "cost-based-routing"
  "usage-based-routing-v2"
  "usage-based-routing"
  "provider-budget-routing"
)

strategy=$(python3 -c "
import yaml, sys
cfg = yaml.safe_load(open('$CONFIG'))
print(cfg.get('router_settings', {}).get('routing_strategy', ''))
" 2>/dev/null)

if [[ -z "$strategy" ]]; then
  echo "OK: no routing_strategy set (default applies)"
  exit 0
fi

for v in "${VALID_STRATEGIES[@]}"; do
  [[ "$strategy" == "$v" ]] && { echo "OK: routing_strategy='$strategy'"; exit 0; }
done

echo "ERROR: invalid routing_strategy: '$strategy'" >&2
echo "Valid options: ${VALID_STRATEGIES[*]}" >&2
exit 1
