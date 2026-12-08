#!/usr/bin/env bash
# 上游 LLM 的 structured output 是否正常：在 staging 的 backend pod 內，用 chepb 實際的 LangChain 路徑
# （get_structured_llm／get_default_structured_llm 加 with_structured_output）各打 N 次，json_schema 全過才算正常。
# chepb 只走 json_schema（function_calling 開關已移除）；function_calling 一併量，只當對照。
#
# 為什麼需要：2026-09-02 上游壞掉時，症狀先是「只推理、text_tokens=0、回佔位字串」，
# 後來變成「會輸出 209 個 token、但吐的是 markdown 包住的自然語言」。第二種很像復原
# （有輸出了！），實際上 schema 完全沒被遵守，照著切回去會讓分類節點再次全數 fail-closed。
# 判準不是「有沒有輸出」，是「json_schema 模式下能不能解析成 schema」。
#
# 用法：
#   scripts/ops/llm-structured-check.sh                    # 預設 context envcite-staging
#   scripts/ops/llm-structured-check.sh <kubectl-context>  # 指向 staging 叢集的其他 context
# 只支援 staging：namespace 寫死 chepb-staging，不能拿來查正式區。
# 會對上游 LLM 實際送出 2 個 client × 2 種 method × N 次（N=3，共 12 次）請求，每次最多等 120 秒；
# 只在懷疑上游出問題時手動跑，不要放進排程或迴圈。
# 環境變數 KUBECTL 可指定 kubectl 執行檔（預設 PATH 上的 kubectl）。
# 依賴 backend 映像內的程式碼庫模組（chepb.shared.infrastructure.llm.client、classify_and_extract、prompts）；
# 程式碼庫改名或搬移這些模組時要同步改這裡。
#
# exit code：0 json_schema 全過；1 json_schema 未全過（分類節點會 fail-closed）；
#            2 用法錯誤、連不上叢集、找不到 running 的 backend pod，或檢查程式在 pod 內執行失敗。
# 不寫暫存檔：檢查程式經 stdin 交給 pod 內的 python，本機與 pod 都不落地，並行執行不會互蓋。
# kubectl 一律帶 --context，不依賴共用的 current-context。

set -euo pipefail

KUBECTL=${KUBECTL:-kubectl}

usage() {
  echo "用法：$0 [kubectl-context]（預設 envcite-staging；只支援 staging）" >&2
  echo "可用 kubectl context：$("$KUBECTL" config get-contexts -o name 2>/dev/null | tr '\n' ' ')" >&2
  exit 2
}

[[ $# -le 1 ]] || usage
case "${1:-}" in
  -*) usage ;;
esac
CTX=${1:-envcite-staging}

NS=chepb-staging
SELECTOR=app=chepb-backend
CONTAINER=backend
# pod 內檢查程式以這個 exit code 表示「json_schema 未全過」，與 python 本身出錯（1）區分。
NOT_ALL_PASSED=10

kc() { "$KUBECTL" --context "$CTX" "$@"; }

pods=$(kc -n "$NS" get pods -l "$SELECTOR" --field-selector=status.phase=Running \
  -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}') || {
  echo "無法列出 $NS 的 backend pod（context $CTX）：連線、權限或 context 有誤。" >&2
  exit 2
}
BE=${pods%%$'\n'*}
[[ -n "$BE" ]] || {
  echo "$NS 內找不到 running 的 backend pod（$SELECTOR）。" >&2
  exit 2
}
echo "backend pod: $NS/$BE（context $CTX）"

set +e
kc -n "$NS" exec -i "$BE" -c "$CONTAINER" -- python -u - "$NOT_ALL_PASSED" <<'PY' 2>&1 | grep -v 'transformers'
import asyncio, sys
sys.path.insert(0, "/app/src")
from chepb.shared.infrastructure.llm.client import get_structured_llm, get_default_structured_llm
from chepb.contexts.regulations.application.graph.nodes.classify_and_extract import ClassifyAndExtractOutput
from chepb.contexts.regulations.application.prompts import render_prompt

N = 3
NOT_ALL_PASSED = int(sys.argv[1])


async def main() -> int:
    print("現行做法：只走 json_schema（function_calling 開關已移除）；function_calling 一併量，只當對照")
    msgs = [{"role": "system", "content": render_prompt("classify_and_extract")},
            {"role": "user", "content": "工廠露天燃燒廢棄物會被罰多少錢？"}]
    score = {}
    for name, factory in (("structured", get_structured_llm), ("default", get_default_structured_llm)):
        for method in ("json_schema", "function_calling"):
            ok = 0
            for _ in range(N):
                try:
                    chat = factory(max_tokens=1536).with_structured_output(ClassifyAndExtractOutput, method=method)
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
        return 0
    print(f"→ json_schema 未全過（{js}/{N}）：分類節點會 fail-closed，先查上游是否改了模型或停用 guided decoding。")
    print("  （上游可能『有輸出』但不遵守 schema，看起來像好了，實際仍會解析失敗。）")
    return NOT_ALL_PASSED


sys.exit(asyncio.run(main()))
PY
rc=${PIPESTATUS[0]}
set -e

case "$rc" in
  0) exit 0 ;;
  "$NOT_ALL_PASSED") exit 1 ;;
  *)
    echo "檢查程式在 pod 內執行失敗（exit $rc）：見上方輸出。" >&2
    exit 2
    ;;
esac
