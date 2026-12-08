#!/usr/bin/env bash
# 上游 LLM 的 structured output 是否正常：以 chepb 實際的 LangChain 路徑各打 N 次，json_schema 全過才算正常。
#
# 用法：scripts/ops/check-llm-structured-output.sh <kubectl-context>   （只查測試區，namespace 固定 chepb-staging）
#
# 為什麼需要：2026-09-02 上游壞掉時，症狀先是「只推理、text_tokens=0、回佔位字串」，後來變成
# 「會輸出 209 個 token、但吐的是 markdown 包住的自然語言」。第二種很像復原（有輸出了），實際上
# schema 完全沒被遵守，照著切回去會讓分類節點再次全數 fail-closed。
# 判準不是「有沒有輸出」，是「json_schema 模式下能不能解析成 schema」。
#
# chepb 只走 json_schema；function_calling 一併量，只當對照。
# 依賴 backend 映像內的模組路徑（見 README「依賴程式碼庫的檔案」）：程式碼庫改名就會 ImportError。
# 會把暫存腳本 cp 進 backend pod 的 /tmp 執行後刪除，並實際呼叫上游 LLM（約 12 次）。

set -uo pipefail

usage() {
  echo "用法：$0 <kubectl-context>" >&2
  echo "可用 kubectl context：$(kubectl config get-contexts -o name 2>/dev/null | tr '\n' ' ')" >&2
  exit 2
}

[[ $# -eq 1 && -n "$1" ]] || usage
CTX=$1
K=${KUBECTL:-kubectl}
NS=chepb-staging

kc() { "$K" --context "$CTX" "$@"; }

BE=$(kc get pods -n "$NS" --no-headers 2>/dev/null \
  | grep 'chepb-backend-' | grep Running | head -1 | awk '{print $1}')
[[ -n "$BE" ]] || { echo "找不到 running 的 chepb-backend pod" >&2; exit 1; }
echo "backend pod: $BE"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

cat > "$TMP/llm_check.py" <<'PYEOF'
import asyncio, sys
sys.path.insert(0, "/app/src")
from chepb.shared.infrastructure.llm.client import get_structured_llm, get_default_structured_llm
from chepb.contexts.regulations.domain.consultation_schemas import ClassifyAndExtractOutput
from chepb.contexts.regulations.application.prompts import render_prompt

N = 3
async def main():
    msgs = [{"role": "system", "content": render_prompt("classify_and_extract")},
            {"role": "user", "content": "工廠露天燃燒廢棄物會被罰多少錢？"}]
    score = {}
    for name, f in (("structured", get_structured_llm), ("default", get_default_structured_llm)):
        for method in ("json_schema", "function_calling"):
            ok = 0
            for _ in range(N):
                try:
                    chat = f(max_tokens=1536).with_structured_output(ClassifyAndExtractOutput, method=method)
                    await asyncio.wait_for(chat.ainvoke(msgs), timeout=120)
                    ok += 1
                except Exception:
                    pass
            score[(name, method)] = ok
            print(f"  {name:11} {method:16} {ok}/{N}")
    js = min(score[("structured", "json_schema")], score[("default", "json_schema")])
    print()
    if js == N:
        print(f"→ json_schema {N}/{N} 全過：現行結構化輸出正常。")
    else:
        print(f"→ json_schema 未全過（{js}/{N}）：分類節點會 fail-closed，先查上游是否改了模型或停用 guided decoding。")
        print("  （上游可能『有輸出』但不遵守 schema，看起來像好了，實際仍會解析失敗。）")
asyncio.run(main())
PYEOF

REMOTE=/tmp/_llm_structured_check.py
kc cp "$TMP/llm_check.py" "$NS/$BE:$REMOTE" -c backend >/dev/null
kc exec -n "$NS" "$BE" -c backend -- python "$REMOTE" 2>&1 | grep -v 'transformers'
kc exec -n "$NS" "$BE" -c backend -- rm -f "$REMOTE" >/dev/null 2>&1
