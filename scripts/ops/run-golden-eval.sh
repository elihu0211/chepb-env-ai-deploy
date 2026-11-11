#!/usr/bin/env bash
# 手動觸發黃金測試集評估（四桶分層，真實 LangGraph pipeline）。同一份 CronJob 範本另供 staging 的 nightly
# 排程使用（寫庫、逐題比對、告警；見下方「手動 Job 預設不寫庫」段）。
#
# 本檔不寫死題數：題庫增刪與封存切分都會讓它過期（2026-09-05 實測：曾停在 516／515）。
# 權威值是執行期自題庫解析的 ITEM_COUNT，啟動時就印在「題庫」那行並作為進度分母——
# 要引用題數請以那個為準，不要照抄註解。
#
# 題庫隨映像出貨（backend/src/chepb/cli/golden_sets/），Job 不需要任何另外送進去的檔案，
# 本機也不需要 docs repo checkout。dev 題庫（regulations-golden-eval.yaml）與 age 加密的
# held-out 封存集（golden_sets/sealed/）都在映像內：
#   全量模式預設一併跑封存集——叢集的 CronJob 以 SealedSecret 掛入私鑰，報告多一個 heldout 區塊，
#   只給分桶彙總；沒有私鑰時報告寫 heldout.status=not_run，不靜默。
#     --require-heldout   封存集因任何原因沒能跑（缺私鑰、缺檔）就在開跑前失敗；無人值守的排程用這個
#     --no-heldout        不跑封存集
#   --items 窄集合除錯時不跑封存集。
#
# 手動 Job 預設**不寫庫、不擋退步、不要求封存集**：
#   CronJob 的命令（nightly 要的樣子）帶 --persist --fail-on-regression --require-heldout——結果寫進
#   evaluation.golden_eval_runs 並與上一夜逐題比對、顯著退步就失敗、封存集沒跑成就失敗。手動實驗常故意失敗、
#   也不該留下基線，所以本腳本在後面接 --no-persist --no-fail-on-regression --no-checkpoint-progress --no-require-heldout 關掉它們
#   （要求封存集仍用 --require-heldout 明示）。
#     --persist           手動產生一筆**正式基線**：不關掉上面任何一個旗標，行為與 nightly 完全相同——寫庫、
#                         與上一輪逐題比對（顯著退步就 exit 1）、設分數 gauge 並讓 /metrics 在結束後停留。
#                         只適用全量：不得與 --items、--no-gate、--no-heldout 併用。
#                         手動 Job 的 gauge 也會被 ServiceMonitor 抓進趨勢；只在確定這一輪要成為基線時用。
#
# 用本機的題庫檔做實驗（未合併的題庫改動）走 --overlay-file（見下方同名段），不另有「送題庫」的
# 步驟——覆蓋的是**映像內那個題庫檔**，報告 provenance 的 golden_set_sha256 會反映它：
#   --overlay-file backend/src/chepb/cli/golden_sets/regulations-golden-eval.yaml:\
#                  /app/src/chepb/cli/golden_sets/regulations-golden-eval.yaml
#
# 另可用 --intent 改跑智慧對話式查詢意圖分類器題庫（見下方「--intent」段）。
#
# 用法：
#   scripts/ops/run-golden-eval.sh [--items id,id,...] [--no-gate] [--job NAME]
#                                  [--image TAG] [--concurrency N] [--rerun-infra-degraded N]
#                                  [--require-heldout | --no-heldout] [--persist]
#   scripts/ops/run-golden-eval.sh --intent [--items id,id,...] [--job NAME]
#   scripts/ops/run-golden-eval.sh --smart-query-answer [--arm LABEL] [--round LABEL] [--dump-contexts] [--items id,...]
#                                  [--image TAG] [--set-env LLM_UPSTREAM_CACHE_NONCE=rN] [--job NAME]
#   scripts/ops/run-golden-eval.sh --petition-assignment [--items id,...] [--image TAG]
#                                  [--set-env LLM_UPSTREAM_CACHE_NONCE=rN] [--job NAME]
#   scripts/ops/run-golden-eval.sh --measure-classify [--items id,...] [--job NAME] [--image TAG]
#                                  [--overlay-file LOCAL:/容器/絕對路徑]...
#   scripts/ops/run-golden-eval.sh --measure-subsumption [--items id,...] [--job NAME] [--image TAG]
#                                  [--overlay-file LOCAL:/容器/絕對路徑]...
#   scripts/ops/run-golden-eval.sh --kg-ab cites|penalty-span|penalty-span-baseline [--repeat N]
#                                  [--arm-b-template NAME=LOCAL] [--kg-ab-arg ARG]... [--job NAME] [--image TAG]
#   scripts/ops/run-golden-eval.sh --extract-cri-log < 節點上的 0.log > report.json   # 取不到報告時的復原
#   scripts/ops/run-golden-eval.sh --self-test
#
# 叢集：預設 staging（NAMESPACE=chepb-staging、KUBE_CONTEXT=default）；正式區用
#   NAMESPACE=chepb KUBE_CONTEXT=twcc-prod scripts/ops/run-golden-eval.sh ...
#   兩區的 CronJob 範本都來自 apps/components/golden-eval（env／標籤／掛載與
#   chepb-backend 同源、帶一天的 ttlSecondsAfterFinished），不需要另外修補 spec。
#
# Langfuse trace 預設關閉：golden-eval-overrides.yaml 把 Job 的 OTEL_EXPORTER_OTLP_ENDPOINT 設成空字串，
#   評測不送 trace、不同步 dataset、不寫 dataset run 與 judge 分數。報告（report.json／Job 日誌）
#   才是真值，判分與 exit code 不讀 Langfuse。原因：一題約 45 個 span、4MB 原始資料，
#   2026-09-28～29 兩天在正式區 Langfuse 灌進 34GB，是 09-29 /data 驅逐的直接原因。
#   要看完整 trace（單次除錯、題數要少）才用 --set-env 開回，指向該區後端用的 Langfuse 端點：
#     EP=$(kubectl --context <ctx> -n <ns> get deploy chepb-backend \
#            -o jsonpath='{.spec.template.spec.containers[?(@.name=="backend")].env[?(@.name=="OTEL_EXPORTER_OTLP_ENDPOINT")].value}')
#     scripts/ops/run-golden-eval.sh --items a-01,b-02 --no-gate --set-env OTEL_EXPORTER_OTLP_ENDPOINT="$EP"
#   Langfuse 的 👎 候選池重跑（run_golden_eval --feedback-candidates）需要讀 Langfuse，也要這樣開。
#
# 送 Job 前的磁碟餘裕檢查（--ignore-disk-guard 可明示略過）：評測會在節點上產生大量寫入
#   （映像、日誌、依設定可能還有 trace），2026-09-29 正式區 /data 剩 20% 時 kubelet 開始驅逐 pod。
#   所以建立 Job 之前先唯讀查每個節點的 imagefs 可用比例（kubelet stats summary，也就是 kubelet
#   驅逐判斷用的同一個數字）與 DiskPressure 狀況：可用比例低於門檻，或有 DiskPressure，就拒絕
#   建立並印出原因。門檻不在本檔手填：讀 apps/base/alerts/
#   chepb-alerts.yaml 的 NodeDataDiskBelowEarlyWarning（可用 <35% 的預警告警）的門檻，
#   告警一響、這裡就不讓你再加負載。讀不到節點資料或門檻時一律拒絕（fail closed），
#   確定要跑再帶 --ignore-disk-guard。
#
# 範例：
#   scripts/ops/run-golden-eval.sh                        # 全量（dev 題庫＋封存集，約 80 分鐘，2026-10 staging 實測）
#   scripts/ops/run-golden-eval.sh --items eid-001,par-003 # 只跑指定題目（除錯用）
#   scripts/ops/run-golden-eval.sh --items par-001,par-013 --no-gate
#                                                        # 窄集合不套門檻（見下方「--no-gate」段）
#   scripts/ops/run-golden-eval.sh --items par-001,par-013 --job par-r2 --set-env LLM_UPSTREAM_CACHE_NONCE=r2
#                                                        # 窄集合的另一輪：每輪一個 Job、換快取鍵（見 --repeat 段）
#
# --image：把 Job 的 backend 映像釘死成指定 tag（或完整 image ref）。**多組對照必用**。
#   `--from=cronjob` 取的是 CronJob 當下的映像，而 main 每十幾分鐘部署一次，所以各組
#   在不同時間建立就會靜默釘到不同版本。2026-09-02 實測：一次六組的參數掃描橫跨四個
#   git commit，護欄題的「迴歸」其實來自程式碼差異而非受測設定，整輪作廢。
#   報告 provenance 的 git_commit 事後偵測得到，但那時時間已經花掉了；這個旗標是事前預防。
#
#   用法：先取一次 tag，四組都帶同一個值——
#     TAG=$(kubectl -n chepb-staging get deploy chepb-backend \
#             -o jsonpath='{.spec.template.spec.containers[0].image}' | sed 's/.*://')
#     for arm in a b c; do scripts/ops/run-golden-eval.sh --image "$TAG" --job "sweep-$arm" ...; done
#
# --no-gate：只影響 **exit code**，不影響報告內容——分桶通過率、逐桶 scored/excluded、
#   amount_accuracy 一律都在 report.json 裡，帶不帶這個旗標都一樣。所以「量基線」從來不
#   需要它，讀報告即可。
#
#   它唯一的正當用途是窄集合除錯：`--items` 只跑幾題時，沒跑到的桶會被判 NOT_APPLICABLE，
#   跑到的桶則因為分母太小而通過率無意義，此時讓 exit code 恆為 0 才不會誤報。故本腳本
#   要求 `--no-gate` 必須與 `--items` 同時出現。
#
#   為什麼要擋：門檻原本是 0.95/0.90/0.80/0.90（方法論的建議起始值，從未校準），而實測
#   基線在 0.39～0.54，套上去必然四桶全紅，於是每一次執行都習慣性帶 `--no-gate`——所有
#   存檔報告的 `threshold` 皆為 null，閘門形同不存在，報告卻寫著 `gate.passed: true`。
#   2026-09-02 已依實測基線把門檻校準成地板（MR !815），例行全量從此應該讓它真的判定；
#   再習慣性帶著這個旗標，等於把剛修好的閘門又關掉一次。
#
# --overlay-file LOCAL:/容器/絕對路徑（可重複）：用本機檔案覆蓋映像內的單一路徑。
#   為什麼需要：`--image` 假設每一臂都有已建好的映像，但 **MR pipeline 不建映像**
#   （`.build-image` extends `.on-main`），未合併分支在叢集內沒有
#   任何可跑的映像——要為未合併的改動做對照組，過去只剩「先合併再量」這條把因果顛倒
#   的路。改成兩臂跑同一個映像、只差被覆蓋的那幾個檔案，對照條件反而比兩個各自建出來
#   的映像更乾淨（連 base image 與其他層都保證同一份）。
#
#   兩臂都要帶這個旗標，只換 LOCAL 檔案內容——否則「有沒有經過覆蓋機制」本身就成了
#   兩臂之間的第二個變數。
#
#   掛載失敗是**靜默**的（subPath 打錯字只會讓容器照跑映像內的原檔，一輪跑完才發現量
#   到的是沒改過的那版），所以每個覆蓋檔的 sha256 由本腳本算好經 env 傳入，容器啟動時
#   自己比對，不符就以 exit 9 當場失敗。實際比對到的雜湊也印在容器 log 的
#   `OVERLAY_SHA256` 行，事後可複查那一輪跑的到底是哪一版。
#
# --concurrency N：本 Job 同時跑幾題。叢集內所有評估 Job 另外共用一個全域名額（embedding
#   閘門容量 × GOLDEN_EVAL_CONCURRENCY_PER_GATE_SLOT，由 CLI 在容器內向 /admission 讀容量後
#   推導，存在 state Valkey），超過的題目在 Job 內排隊等名額，不必先查別人跑了多少。
#   2026-09-29 staging：同時約 10 題在跑時 SKOS fail_closed 13–21%，2 題時為 0。
#
#   A/B 兩臂：兩個 Job 同時建立、--concurrency 都設成全域上限即可——兩臂的題目輪流拿名額，
#   在同一時段交錯執行（保留同時段對照），總量又不會超過上限。不要改成先跑完一臂再跑另一臂，
#   兩臂會落在不同的叢集負載下。
#
# --rerun-infra-degraded N：基礎設施降級（SKOS fail_closed 等，報告 invalid_samples 一節）的
#   題目在本輪內最多重跑 N 輪；仍降級者列為無效樣本，不計入通過率分母。
#
# --repeat：**主模式（run_golden_eval）已不接受大於 1 的值**——nonce 在同一 Job 內固定，同一 Job 內重跑會拿到
#   同樣的上游快取回應，各輪不是獨立樣本、變異被低估（見 run_golden_eval 的 `_REPEAT_REJECTION`）。單次全量的逐題
#   verdict 有可觀的 run-to-run 變異（2026-08-31 實測：同一份題庫、同一個判分器，兩輪淨值只差 1 題，逐題卻
#   翻轉 45 題），拿單次結果比較修法前後會把雜訊讀成效果。要判斷一次修法有沒有造成位移，先用窄集合各輪
#   一個 Job（`--set-env LLM_UPSTREAM_CACHE_NONCE=rN`：換上游 LLM 快取鍵）量出該
#   集合自己的雜訊帶，再看位移有沒有超過它。
#   （--kg-ab 的 --repeat 是另一支 CLI 的參數，不受影響。）
#   scripts/ops/run-golden-eval.sh --measure-classify --image "$TAG" --job mc-a1
#                                                        # 只量 classify_and_extract 的
#                                                        # answer_type（dev 題庫，約十餘分鐘）
#   scripts/ops/run-golden-eval.sh --intent               # 智慧對話式查詢意圖題庫（約 3 分鐘）
#   scripts/ops/run-golden-eval.sh --intent --items mix-10 # 只跑指定意圖題目
#   scripts/ops/run-golden-eval.sh --self-test             # 純本機回歸測試，不碰叢集
#
# --smart-query-answer：
#   跑 chepb.cli.run_smart_query_answer_eval——整條智慧對話式查詢管線的**答案品質**評測（降級率、保留語
#   位置、引用覆蓋、接地剝除、作答閘門、首個輸出時間），題庫是 backend/src/chepb/cli/golden_sets/
#   smart-query-answer-cases.yaml。design D11 的兩臂對照用：對照臂＝現行 main 映像、實驗臂＝換契約後的映像。
#
#   **一次執行＝一輪＝一個快取鍵**：上游會快取相同請求，多輪必須各建一個 Job 並帶不同的
#   `--set-env LLM_UPSTREAM_CACHE_NONCE=<新值>`，不要在同一 Job 內重跑（那量到的是快取）。
#   **兩臂必須釘同一個時間點取得的映像**：先取一次 tag，兩臂各自帶 `--image`（見上方 --image 段）；
#   對照臂的 tag 要在合併換契約的 MR 之前取好——合併後 staging 自動部署，舊管線就沒有映像可指了。
#   `--arm` 與 `--round` 只是寫進報告的標籤（如 control／experiment、r1／r2／r3）。
#   `--dump-contexts`：報告多一個 `contexts` 欄，逐題存實際送進生成的候選清單（代號、文件名、頁碼、原文、切句），
#   供 openspec smart-query-sentence-level-citation 的 4.4 離線配對渲染新舊提示詞量輸入 token；報告體積會明顯變大，平常不開。
#   題庫隨映像出貨：兩臂釘同一個 --image 就是同一份題庫；要用本機尚未合併的題庫版本，兩臂都帶同一個
#   --overlay-file（見該段）。
#   比較：python -m chepb.cli.run_smart_query_answer_eval --compare --control … --experiment …
#   會連叢集的只有量測；正式區用 NAMESPACE=chepb KUBE_CONTEXT=twcc-prod（執行前先經使用者同意）。
#   退出碼：量測沒有門檻（報告 gate.mode 為 report_only），0 量測完成、2 量測不成立（整輪沒有一題產出答案）；
#   門檻只在 --compare（design D11 判準 1–6）：0 無 FAIL、1 有 FAIL、2 輸入不成立或任一臂沒有有效觀測。
#
# --petition-assignment：
#   跑 chepb.cli.run_petition_assignment_eval——公害陳情**分案**準確率，題庫是
#   backend/src/chepb/cli/golden_sets/petition-assignment-cases.yaml。
#   **一次執行＝一輪＝一個快取鍵**：同 --smart-query-answer，上游會快取相同請求，多輪必須各建一個 Job
#   並帶不同的 `--set-env LLM_UPSTREAM_CACHE_NONCE=<新值>`；不接受 --repeat（同一 Job 內重跑量到的是快取）。
#   報告含 Wilson 95% 區間、依標註依據分組的準確率、per-class P/R/F1、混淆矩陣、升級召回。
#   標註未經承辦複核，準確率不可當絕對指標（見題庫 header）。
#
# --intent：
#   跑 chepb.cli.run_intent_classifier_eval（智慧對話式查詢分類器的準確率）。
#   題庫是 backend/src/chepb/cli/golden_sets/intent-cases.yaml，隨映像出貨。CronJob 定義本身完全不動，
#   只在建立一次性 Job 時 override 容器要跑的 CLI。
#
#   它只需要 LLM 連線（不碰 embedding），題庫小，約 3 分鐘，與全量 golden eval 的
#   約 80 分鐘不是同一個量級——改 classify_answer_type.j2 之後隨手驗一次是可行的。
#
# --measure-classify：
#   跑 chepb.cli.measure_classify_accuracy（諮詢管線 classify_and_extract 的 answer_type
#   準確率）。題庫就是同一份 dev 題庫（regulations-golden-eval.yaml）——那支 CLI 用題目既有的
#   expected_answer_type 當標註，不需要另一份題庫，所以這個模式與全量模式的差別**只有容器內跑哪支
#   模組**；封存集不參與（這支工具為調參時隨手量分類用）。
#
#   用途是 schema／prompt 形狀改動的兩臂對照：`ClassifyAndExtractOutput` 的欄位增刪視同
#   行為變更（backend/AGENTS.md），但全量端到端一輪約 80 分鐘、且逐題 verdict 的 run-to-run
#   變異大到單輪對單輪讀不出小位移。schema 形狀的因果效應本來就發生在分類節點，這支只跑
#   那一次 LLM 呼叫，dev 題庫約十餘分鐘，兩臂各三輪是可行的。多輪請建多個 Job（--job 區分）。
#
# --measure-subsumption：
#   改跑 chepb.cli.measure_subsumption_verdict——量 `MinorPremise.subsumption_verdict`（涵攝
#   判定）的準確率。題庫不是主題庫，而是映像內的 subsumption-perturbation-golden-set-v1.yaml
#   （`chepb.cli._subsumption_perturbation` 生成，模組 docstring 有完整
#   設計）——主題庫沒有任何一題標註正確的涵攝判定，這份題庫改用正解可由法條文字直接推定的自撰
#   最小案例，不需要人工標註者。
#
#   用途同 --measure-classify：`MinorPremise` 欄位順序視同行為變更（backend/AGENTS.md），
#   但欄位順序是 Python 類別定義、不像 .j2 能在 process 內熱覆寫，對照組一律靠
#   --overlay-file 覆蓋 legal_reasoning_schema.py（與同動的 generate_penalty_lookup.j2）分兩次
#   個別執行；CLI 支援 --baseline-report 讀入另一次的報告逐題配對比較（McNemar 符號檢定）。
#
#   跟 --measure-classify 一樣沒有 --repeat（多輪請建多個 Job），也不接受 --no-gate（這支
#   CLI 沒有門檻，報告 gate.mode 為 report_only，exit code 只分「量測完成 0」與「量測不成立 2」）。
#
# --kg-ab MODE：
#   跑 chepb.cli.run_kg_extraction_ab（KG 抽取 prompt 的兩臂量測，模組 docstring 有完整設計）。
#   用途是改 cites_extraction.j2／interpretation_penalty_span.j2 **之前**先量：兩臂在同一個
#   pod 內逐條交錯（臂 A＝映像內 .j2、臂 B＝記憶體熱覆寫的候選模板），全程唯讀、不寫回資料庫。
#
#     cites                  分層抽樣條文，確定性指標（條號格式、可解析率、字面引用召回…）
#     penalty-span           對映像內的 penalty-span-golden-set-v1.yaml 黃金集
#     penalty-span-baseline  不呼叫 LLM，為 reg.interpretations 已存段落標註對同一份黃金集計分
#
#   --arm-b-template NAME=LOCAL：本機候選模板。以既有 --overlay-file 機制做成 ConfigMap、
#     掛到容器內 **另一個** 路徑（/etc/chepb/kg-ab-arm-b-NAME.j2，不覆蓋映像內的 .j2——臂 A
#     要讀的就是那份），同樣在容器啟動時比對 sha256。省略即 A vs A 雜訊帶。
#   --kg-ab-arg ARG（可重複）：原樣附給 CLI，例如 --kg-ab-arg --per-stratum --kg-ab-arg 20。
#     值不可含空白（經 env 傳入後由 shell 斷詞）。
#   --repeat N：CLI 的 --repeat（每輪兩臂各一次）。
#
#
# 為什麼是手動而不是 CI：
#   CI runner 全都在 staging 叢集外——專案專屬 runner 是 Win11 主機上的
#   windows-docker-thin，其餘是 GitLab.com 雲端共享 runner，叢集內查無任何 runner。
#   要讓 CI 跑這個評估，得把叢集憑證交給外部 runner；而全量要跑約 80 分鐘，也不符合 CI 的
#   job timeout 與 runner 佔用模型。
#   CI 端只保留 test-llm-quality-guard（判分算子與 prompt 模板的靜態守門，約 3 秒）。
#
# 這支腳本把手動操作收成一個指令：
#   1. kubectl create job --from=cronjob/chepb-run-golden-eval
#   2. 等 pod 起來（題庫在映像內，沒有「送題庫」的時機窗口）
#   3. 輪詢等它跑完，同時用 `kubectl logs -f` 把 log 串到本機
#   4. 從串流（退而求其次 `kubectl logs`，重試＋退避）用 marker 夾出報告 JSON；
#      讀不到就大聲失敗，印出 Job／pod／節點與可直接貼上的復原指令
#
# 取報告不能只靠容器結束後再讀一次：節點上的 containerd-image-prune CronJob 會定期清掉已結束的
# container，`kubectl logs` 事後會回 `unable to retrieve container logs`，但報告仍在節點的
# /var/log/pods/ 底下。根因與復原見檔內「取報告」一段與 --extract-cri-log。
#
# 報告輸出：預設寫到主 checkout 的 `.git/golden-eval/`（跨 worktree 共用、比任何一棵
# 樹長壽，理由見下方 OUT_DIR 那段），不是 cwd。要換位置設 GOLDEN_EVAL_OUT_DIR。

set -euo pipefail

# 抽成函式供 --self-test 與正式流程共用同一份邏輯，不會出現「測試測的是另一份拷貝」。
#
# 只在看到 END marker 才輸出：log 讀到一半斷線（串流中斷、容器被移除）時只有 START 沒有 END，
# 若照舊把已緩衝的半截 JSON 印出來，呼叫端會把它當成報告存檔，後面才炸出不合法 JSON。
# 現在這種情況輸出為空，由呼叫端判定「還沒拿到報告」。
_extract_report() {
  awk '
    /===GOLDEN_EVAL_REPORT_JSON_START===/ {
      capture = 1
      n = 0
      sub(/.*===GOLDEN_EVAL_REPORT_JSON_START===/, "")
      if (length($0)) buf[++n] = $0
      next
    }
    /===GOLDEN_EVAL_REPORT_JSON_END===/ {
      if (capture) {
        sub(/===GOLDEN_EVAL_REPORT_JSON_END===.*/, "")
        if (length($0)) buf[++n] = $0
        for (i = 1; i <= n; i++) print buf[i]
      }
      capture = 0
      next
    }
    capture { buf[++n] = $0 }
  '
}

# 節點上 /var/log/pods/<ns>_<pod>_<uid>/<container>/0.log 是 CRI 格式，每行
# `<時間戳> <stdout|stderr> <P|F> <內容>`：P＝這一行過長被切段、要與下一段接回去，F＝行結束。
# `kubectl logs` 讀不到時，這是唯一還在的報告來源（見下方「取報告」一段的根因說明）。
_cri_log_to_text() {
  awk '
    {
      rest = $0
      for (f = 0; f < 2; f++) { i = index(rest, " "); rest = (i ? substr(rest, i + 1) : "") }
      i = index(rest, " ")
      tag = (i ? substr(rest, 1, i - 1) : rest)
      buf = buf (i ? substr(rest, i + 1) : "")
      if (tag != "P") { print buf; buf = "" }
    }
    END { if (buf != "") print buf }
  '
}

# 串流擷取檔的挑選：目錄裡 stream.1 … stream.N 是每次（重新）連線各寫一份，整份重讀、不做增量
# 去重，所以由新到舊取第一份「含完整報告」的就是答案。最新那份可能是容器結束後重連到的空檔，
# 或是連線中斷的半截，因此不能只看最後一份。
_report_from_streams() {
  local dir=$1 last=$2 n r
  for (( n = last; n >= 1; n-- )); do
    [[ -f "$dir/stream.$n" ]] || continue
    r=$(_extract_report < "$dir/stream.$n")
    if [[ -n "$r" ]]; then printf '%s' "$r"; return 0; fi
  done
  return 1
}

# 全量 golden eval 在 CronJob 命令之外要追加的旗標（印到 stdout，開頭帶空白）。
# CronJob 的命令本身就是 nightly（--persist --fail-on-regression --require-heldout，見
# components/golden-eval/cronjob-run-golden-eval.yaml）；手動 Job 預設在 GOLDEN_EVAL_EXTRA_ARGS 後面接
# --no-* 關掉它們（argparse 取後者），除非明示 --persist（手動產生正式基線，與 nightly 同一組、不關任何一個）。
# --checkpoint-progress（逐題進度落庫、斷點續跑）依附 --persist，所以跟著一起關。
# 抽成函式：--self-test 與正式流程共用同一份。
#   $1 persist（非空＝--persist）  $2 require_heldout（非空＝明示 --require-heldout）
golden_profile_args() {
  local persist="$1" require_heldout="$2"
  [[ -n "$persist" ]] && return 0
  printf ' --no-persist --no-fail-on-regression --no-checkpoint-progress'
  if [[ -n "$require_heldout" ]]; then printf ' --require-heldout'; else printf ' --no-require-heldout'; fi
}

# Job spec 組裝邏輯抽成變數：`--self-test` 與正式流程共用同一份，避免測試測到另一份拷貝
# （同 _extract_report 既有慣例）。
read -r -d '' SPEC_BUILDER_PY <<'SPEC_PY_EOF' || true

import json, os, sys

spec = json.load(sys.stdin)
extra_args, eval_cli = sys.argv[1:3]

# `kubectl create job --from=cronjob/X` 會在產出的 Job 上掛 ownerReferences 指向該
# CronJob，且 controller=true——也就是把這個手動 Job 認養給 CronJob controller。三個後果
# 都不是我們要的：
#
#   1. **級聯刪除。** CronJob 一旦被刪（GitOps 重新套用整份 manifest、改名、搬 overlay），
#      所有掛在它名下的手動 Job 連同正在跑的一起被垃圾回收。一輪全量要跑一個多小時，被無關
#      的部署動作腰斬而且沒有任何訊息說明原因。
#   2. **佔用 history 名額。** CronJob 的 successfulJobsHistoryLimit/failedJobsHistoryLimit
#      清理是依 ownerReference 認親的，`--keep-job` 保留下來的完成 Job 會被算進去，可能
#      連帶刪掉真正由排程產生的紀錄。
#   3. **UnexpectedJob 警告。** controller 看到自己名下有它沒建過的 Job，每次調諧都發一次
#      Warning 事件，把真正的異常淹掉。
#
# 手動 Job 的生命週期本來就該由執行者自己管（本腳本結束時 delete，或 --keep-job 保留），
# 不該由一個與它無關的 CronJob 決定。摘掉 ownerReferences 讓所有權回到執行者手上；
# `--from=cronjob` 繼承 pod spec 的用途不受影響，那是 template 的事，與認養無關。
spec.get("metadata", {}).pop("ownerReferences", None)

# 摘掉 owner 之後這就是「無 owner 的一次性 Job」，准入（docs/decisions.md D15）要求它自帶
# activeDeadlineSeconds 上限（TTL 已由 CronJob 範本繼承）。這是安全網不是調校值：評估是否卡住
# 由容器內的 --stall-seconds 判斷，這裡只擋容器內看不到的情形（pod 卡在 Init、拉不到映像）。
# 取 7 天，遠長於任何一次評測，不會砍到進度正常的長跑。
spec["spec"]["activeDeadlineSeconds"] = 604800

# CronJob 的 backoffLimit（>0）是給 nightly 的：它帶 --checkpoint-progress，Pod 被殺後新 Pod 從斷點續跑。
# 沒有逐題進度的手動 Job（--no-checkpoint-progress，以及其他 CLI 模式）被殺後重試等於默默從頭再跑
# 數小時、重複打上游，所以一律不重試——被殺就是被殺，由執行者決定要不要重跑。
if "--no-checkpoint-progress" in extra_args or eval_cli != "chepb.cli.run_golden_eval":
    spec["spec"]["backoffLimit"] = 0

# 題庫隨映像出貨，CronJob 不再有等題庫的 init container。叢集裡的 CronJob 若還是舊版（ArgoCD 尚未
# 同步），--from=cronjob 繼承到的 wait-for-golden-set 會無限等一個再也沒人送的檔案，Job 卡在 Init。
# 寧可在這裡擋下並說清楚。
if any(c["name"] == "wait-for-golden-set" for c in spec["spec"]["template"]["spec"].get("initContainers", [])):
    print(
        "ERROR: 叢集中的 CronJob 仍含 wait-for-golden-set init container（題庫改為隨映像出貨之前的舊版）。"
        "等 ArgoCD 同步到新版再執行。",
        file=sys.stderr,
    )
    sys.exit(9)

containers = spec["spec"]["template"]["spec"]["containers"]
main = next(c for c in containers if c["name"] == "run-golden-eval")

# --intent／--measure-classify：容器內改跑另一支 CLI。CronJob 定義本身不動——它是 golden
# eval 的 SSOT，另外兩種模式只是借用同一組憑證／資源／生命週期跑一次性 Job，沒有理由讓
# GitOps 樹多長一份幾乎相同的 CronJob。報告 marker 沿用同一組，_extract_report 因此各
# 模式共用。
#
# 題庫旗標不傳：每支 CLI 都以映像內的題庫為預設（run_golden_eval／measure_classify_accuracy 的
# --golden-set、run_intent_classifier_eval 的 --cases……），這樣「跑的是哪一份題庫」只由映像
# （--image）與 --overlay-file 決定，沒有第三個變數。
if eval_cli != "chepb.cli.run_golden_eval":
    main["command"] = [
        "sh",
        "-c",
        (
            f"python -m {eval_cli} "
            "--output /eval-output/report.json ${EVAL_EXTRA_ARGS}\n"
            "RC=$?\n"
            "echo \"===GOLDEN_EVAL_REPORT_JSON_START===\"\n"
            "cat /eval-output/report.json 2>/dev/null || echo \"$FALLBACK_JSON\"\n"
            "echo \"===GOLDEN_EVAL_REPORT_JSON_END===\"\n"
            "exit $RC\n"
        ),
    ]
    main.setdefault("env", []).insert(0, {"name": "EVAL_EXTRA_ARGS", "value": extra_args})
    # fallback JSON 走 env 而非寫進 command 字面：整段 python 嵌在 shell 單引號字串裡，
    # command 內再出現單引號會提前收掉外層，腳本會以 SyntaxError 收場（2026-09-01 實測）。
    main["env"].insert(1, {"name": "FALLBACK_JSON", "value": json.dumps({"error": "report not produced"})})
# --image：釘死主容器映像。沿用原 repository、只換 tag，避免呼叫端要記整串 registry 路徑；
# 傳入完整 image ref（含 "/"）時則原樣採用。無論有沒有釘，都把最終映像印到 stderr——
# 「這一輪跑的是哪個版本」原本要等報告產出才看得到 provenance，對多組對照太晚了。
# --overlay-file：把單一本機檔案以 ConfigMap subPath 覆蓋映像內的同名路徑。
#
# 為什麼需要：`--image` 假設每一臂都有已建好的映像，而 MR pipeline **不建映像**
# （`.build-image` extends `.on-main`），未合併分支在叢集內因此
# 沒有任何可跑的映像。要為未合併的改動做對照組，過去只剩「先合併再量」這條把因果
# 顛倒的路。覆蓋單一檔案讓兩臂跑同一個映像、只差那個檔案，對照條件反而比兩個各自
# 建出來的映像更乾淨。
#
# 掛載失敗是**靜默**的（subPath 打錯字只會讓容器照跑原檔），所以覆蓋內容的 sha256
# 由呼叫端算好經 env 傳入，容器啟動時自己比對，不符就直接失敗——不讓一輪跑完才發現
# 量到的是沒改過的那一版。
overlays = json.loads(os.environ.get("OVERLAY_JSON", "") or "[]")
if overlays:
    spec["spec"]["template"]["spec"].setdefault("volumes", []).append(
        {"name": "overlay-src", "configMap": {"name": os.environ["OVERLAY_CONFIGMAP"]}}
    )
    for o in overlays:
        main.setdefault("volumeMounts", []).append(
            {"name": "overlay-src", "mountPath": o["path"], "subPath": o["key"], "readOnly": True}
        )
    main.setdefault("env", []).insert(
        0, {"name": "OVERLAY_MANIFEST", "value": json.dumps([[o["path"], o["sha256"]] for o in overlays])}
    )
    guard = (
        "python3 -c \"import hashlib,json,os,sys;"
        "bad=0\n"
        "for p,want in json.loads(os.environ['OVERLAY_MANIFEST']):\n"
        "    got=hashlib.sha256(open(p,'rb').read()).hexdigest()\n"
        "    print('OVERLAY_SHA256 '+got+' '+p,flush=True)\n"
        "    bad |= (got!=want)\n"
        "sys.exit(9 if bad else 0)\" || exit 9\n"
    )
    main["command"][2] = guard + main["command"][2]

pinned = os.environ.get("PIN_IMAGE", "").strip()
if pinned:
    main["image"] = pinned if "/" in pinned else main["image"].rsplit(":", 1)[0] + ":" + pinned
print("image: " + main["image"], file=sys.stderr)

for env in main.setdefault("env", []):
    if env["name"] == "GOLDEN_EVAL_EXTRA_ARGS":
        env["value"] = extra_args
        break
else:
    main["env"].insert(0, {"name": "GOLDEN_EVAL_EXTRA_ARGS", "value": extra_args})

# --set-env：只加在這一次性 Job 的主容器上，**不動** chepb-regulations-flags ConfigMap。
# 那份 ConfigMap 同時被 chepb-backend Deployment envFrom 進去，改它等於把整個 staging
# 的行為換掉，而對照組的重點恰恰是「其他條件不變」。同名鍵覆寫既有值（envFrom 之後的
# env 本來就贏），新鍵直接附加。
for pair in [x for x in os.environ.get("EXTRA_ENV", "").split("\x1f") if x]:
    k, _, v = pair.partition("=")
    for env in main["env"]:
        if env.get("name") == k:
            env["value"] = v
            env.pop("valueFrom", None)
            break
    else:
        main["env"].append({"name": k, "value": v})
    print("env: " + k + "=" + v, file=sys.stderr)

json.dump(spec, sys.stdout)
SPEC_PY_EOF

# 送 Job 前的磁碟餘裕檢查（純函式化：--self-test 與正式流程共用同一份）。
# 輸入：argv[1]＝告警規則檔路徑（門檻來源）；環境變數 KUBECTL／KUBE_CONTEXT。
# 輸出：印原因；exit 0＝放行、3＝餘裕不足或 DiskPressure、4＝無法判斷（fail closed）。
read -r -d '' DISK_GUARD_PY <<'DISK_GUARD_PY_EOF' || true

import json, os, re, subprocess, sys

rules_path = sys.argv[1]
kubectl = os.environ.get("KUBECTL", "kubectl")
ctx = os.environ["KUBE_CONTEXT"]


def kc(*args):
    r = subprocess.run([kubectl, "--context", ctx, "--request-timeout=30s", *args],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:200])
    return json.loads(r.stdout)


def threshold_from_alert(path):
    # 門檻與 NodeDataDiskBelowEarlyWarning 同源：取該告警 expr 裡 `< 0.NN` 的那個數字。
    text = open(path, encoding="utf-8").read()
    m = re.search(r"alert:\s*NodeDataDiskBelowEarlyWarning\b.*?<\s*(0\.\d+)", text, re.S)
    if not m:
        raise RuntimeError("在 %s 找不到 NodeDataDiskBelowEarlyWarning 的門檻" % path)
    return float(m.group(1))


try:
    threshold = threshold_from_alert(rules_path)
    nodes = kc("get", "nodes", "-o", "json")["items"]
    if not nodes:
        raise RuntimeError("叢集沒有任何節點")
    problems = []
    for n in nodes:
        name = n["metadata"]["name"]
        pressure = any(c.get("type") == "DiskPressure" and c.get("status") == "True"
                       for c in n.get("status", {}).get("conditions", []))
        img = kc("get", "--raw", "/api/v1/nodes/%s/proxy/stats/summary" % name)["node"]["runtime"]["imageFs"]
        ratio = img["availableBytes"] / img["capacityBytes"]
        print("磁碟檢查: 節點 %s imagefs 可用 %.1f%%（門檻 %.0f%%）DiskPressure=%s"
              % (name, ratio * 100, threshold * 100, "True" if pressure else "False"))
        if pressure:
            problems.append("節點 %s 有 DiskPressure" % name)
        if ratio < threshold:
            problems.append("節點 %s imagefs 可用 %.1f%% 低於門檻 %.0f%%" % (name, ratio * 100, threshold * 100))
except (RuntimeError, KeyError, ValueError, ZeroDivisionError, OSError) as e:
    print("磁碟檢查: 無法判斷（%s）" % e, file=sys.stderr)
    sys.exit(4)

if problems:
    for p in problems:
        print("磁碟檢查: 拒絕 — " + p, file=sys.stderr)
    sys.exit(3)
DISK_GUARD_PY_EOF

# 進度分母：題庫隨映像出貨，本機檔只用來數題數。部署倉沒有 backend/，找不到就退成「?」，不擋評測；
# 指定 --items 時分母是指定的題數（不是整份題庫，否則 32 題的窄集合會顯示 0 / 484）。
# 純函式化：--self-test 與正式流程共用同一份。
_progress_item_count() {
  local golden_set="$1" items="$2"
  if [[ -n "$items" ]]; then
    awk -F, '{print NF}' <<<"$items"
  elif [[ -f "$golden_set" ]]; then
    python3 -c "import yaml,sys; print(len(yaml.safe_load(open(sys.argv[1],encoding='utf-8'))['items']))" "$golden_set"
  else
    echo "?"
  fi
}

if [[ "${1:-}" == "--self-test" ]]; then
  # 回歸測試：容器端 `cat report.json` 不補結尾換行，緊接著的
  # `echo "===...END==="` 會跟 JSON 最後一行黏在同一行——2026-08-26 冒煙測試
  # 實際撞見過（見 git log），當時的萃取邏輯砍掉整個尾行，連 JSON 收尾的 `}`
  # 一起丟掉，報告變成不合法 JSON。這裡固定用同一個病態樣本防止再犯。
  # 進度分母：指定題目時是題數；沒有本機題庫檔時是 ?（部署倉沒有 backend/）；有檔案時是題庫題數
  tmp_set=$(mktemp)
  printf 'items:\n- {id: a}\n- {id: b}\n- {id: c}\n' >"$tmp_set"
  if [[ "$(_progress_item_count "$tmp_set" "")" != "3" ]]; then echo "FAIL: 全量分母應為題庫題數 3" >&2; rm -f "$tmp_set"; exit 1; fi
  if [[ "$(_progress_item_count "$tmp_set" "x-1,x-2")" != "2" ]]; then echo "FAIL: --items 兩題時分母應為 2" >&2; rm -f "$tmp_set"; exit 1; fi
  rm -f "$tmp_set"
  if [[ "$(_progress_item_count "/nonexistent/golden.yaml" "")" != "?" ]]; then echo "FAIL: 沒有題庫檔時分母應為 ?" >&2; exit 1; fi
  echo "PASS: 進度分母（全量／指定題目／無題庫檔）"
  synthetic_log=$'irrelevant preceding line
===GOLDEN_EVAL_REPORT_JSON_START===
{
  "a": 1,
  "b": [1, 2]
}===GOLDEN_EVAL_REPORT_JSON_END==='
  extracted=$(printf '%s' "$synthetic_log" | _extract_report)
  if ! printf '%s' "$extracted" | python3 -c "import json,sys; json.load(sys.stdin)" 2>/dev/null; then
    echo "FAIL: marker 萃取後不是合法 JSON：" >&2
    printf '%s
' "$extracted" >&2
    exit 1
  fi
  echo "PASS: marker 萃取邏輯正確處理了『收尾 } 與 END marker 同行』的病態樣本"

  # 半截報告（只有 START、沒有 END：串流中途斷線、容器被移除）必須輸出為空。若把緩衝到一半的
  # JSON 當報告交出去，呼叫端會存檔、後面才炸出不合法 JSON，而且會擋住「改用別的來源重試」。
  truncated=$(printf '%s\n' 'noise' '===GOLDEN_EVAL_REPORT_JSON_START===' '{' '  "a": 1,' | _extract_report)
  if [[ -n "$truncated" ]]; then
    echo "FAIL: 只有 START 沒有 END 時應輸出為空（得到：${truncated}）" >&2; exit 1
  fi
  echo "PASS: 半截報告（缺 END marker）輸出為空，不把殘缺 JSON 當報告"

  # 節點上的 CRI 格式 log：過長行被切成 P 段再以 F 收尾、夾 stderr 行與內容為空的行，
  # END marker 與最後一個 `}` 同行。這是 `kubectl logs` 讀不到時唯一還在的來源，復原指令
  # 靠它，所以用同一個病態樣本鎖住「P 段接回、前綴剝除、再交給 _extract_report」整條路徑。
  cri_log=$(printf '%s\n' \
    '2026-10-01T11:06:54.100000000Z stdout F earlier line' \
    '2026-10-01T11:06:54.200000000Z stderr F a warning on stderr' \
    '2026-10-01T11:06:54.300000000Z stdout F ===GOLDEN_EVAL_REPORT_JSON_START===' \
    '2026-10-01T11:06:54.400000000Z stdout F {' \
    '2026-10-01T11:06:54.500000000Z stdout F   "note": "中文 與  空白",' \
    '2026-10-01T11:06:54.600000000Z stdout P   "long": "aaaa' \
    '2026-10-01T11:06:54.600000001Z stdout P bbbb' \
    '2026-10-01T11:06:54.600000002Z stdout F cccc",' \
    '2026-10-01T11:06:54.650000000Z stdout F ' \
    '2026-10-01T11:06:54.700000000Z stdout F   "b": [1, 2]' \
    '2026-10-01T11:06:54.800000000Z stdout F }===GOLDEN_EVAL_REPORT_JSON_END===')
  cri_decoded=$(printf '%s\n' "$cri_log" | _cri_log_to_text | _extract_report)
  if ! cri_check=$(printf '%s' "$cri_decoded" | python3 -c "
import json, sys
d = json.load(sys.stdin)
assert d['long'] == 'aaaabbbbcccc', d['long']
assert d['note'] == '中文 與  空白', d['note']
assert d['b'] == [1, 2], d['b']
" 2>&1); then
    echo "FAIL: CRI 格式 log 解碼後報告不正確：${cri_check}" >&2
    printf '%s\n' "$cri_decoded" >&2
    exit 1
  fi
  echo "PASS: CRI 格式 log（P 段接回、stderr 與空行、END 與 } 同行）解碼後可還原報告"

  # 串流擷取檔的挑選：每次重連各寫一份，要取「由新到舊第一份含完整報告」的——最新那份常是容器
  # 結束後重連到的空檔，或連線中斷的半截。三種形狀都鎖住，缺一種都會在實際收尾時掉報告。
  stream_tmp=$(mktemp -d)
  full_part=$'===GOLDEN_EVAL_REPORT_JSON_START===\n{"k": 1}===GOLDEN_EVAL_REPORT_JSON_END==='
  printf 'line\n===GOLDEN_EVAL_REPORT_JSON_START===\n{"k":' > "$stream_tmp/stream.1"
  printf '%s\n' "$full_part" > "$stream_tmp/stream.2"
  : > "$stream_tmp/stream.3"
  got_stream=$(_report_from_streams "$stream_tmp" 3 || true)
  if [[ "$got_stream" != '{"k": 1}' ]]; then
    echo "FAIL: 應跳過最新的空檔，取到較早那份完整報告（得到：${got_stream}）" >&2; exit 1
  fi
  printf '%s\n' "$full_part" > "$stream_tmp/stream.1"
  printf 'x\n===GOLDEN_EVAL_REPORT_JSON_START===\n{"k":' > "$stream_tmp/stream.2"
  got_stream=$(_report_from_streams "$stream_tmp" 2 || true)
  if [[ "$got_stream" != '{"k": 1}' ]]; then
    echo "FAIL: 最新一份是半截時應退回較早那份完整報告（得到：${got_stream}）" >&2; exit 1
  fi
  printf 'x\n===GOLDEN_EVAL_REPORT_JSON_START===\n{"k":' > "$stream_tmp/stream.1"
  if _report_from_streams "$stream_tmp" 2 >/dev/null; then
    echo "FAIL: 所有串流都沒有完整報告時應回非零" >&2; exit 1
  fi
  rm -rf "$stream_tmp"
  echo "PASS: 串流擷取檔挑選（跳過空檔、退回較早的完整份、全部殘缺時回非零）"

  # --image 釘死映像：多組對照的正確性完全靠它，而它一旦失效是**靜默**的——各組照跑、
  # 報告照出，只有 provenance 的 git_commit 會不同，而那要事後才看得到。故以自測鎖住。
  # 跑的是上面那份 SPEC_BUILDER_PY 本尊，不是拷貝。
  fake_cronjob_job='{"spec":{"template":{"spec":{"containers":[{"name":"run-golden-eval",
"image":"registry.example.com/ns/backend:bk-OLD","env":[]}],"initContainers":[]}}}}'

  pinned_out=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="bk-NEW" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.run_golden_eval" 2>/dev/null)
  got=$(printf '%s' "$pinned_out" | python3 -c "
import json,sys
c=[x for x in json.load(sys.stdin)['spec']['template']['spec']['containers'] if x['name']=='run-golden-eval'][0]
print(c['image'])")
  if [[ "$got" != "registry.example.com/ns/backend:bk-NEW" ]]; then
    echo "FAIL: --image 未正確換掉 tag（得到 ${got}）" >&2; exit 1
  fi

  unpinned_out=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.run_golden_eval" 2>/dev/null)
  got2=$(printf '%s' "$unpinned_out" | python3 -c "
import json,sys
c=[x for x in json.load(sys.stdin)['spec']['template']['spec']['containers'] if x['name']=='run-golden-eval'][0]
print(c['image'])")
  if [[ "$got2" != "registry.example.com/ns/backend:bk-OLD" ]]; then
    echo "FAIL: 未指定 --image 時不得改動映像（得到 ${got2}）" >&2; exit 1
  fi

  full_out=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="other.registry/x/y:z" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.run_golden_eval" 2>/dev/null)
  got3=$(printf '%s' "$full_out" | python3 -c "
import json,sys
c=[x for x in json.load(sys.stdin)['spec']['template']['spec']['containers'] if x['name']=='run-golden-eval'][0]
print(c['image'])")
  if [[ "$got3" != "other.registry/x/y:z" ]]; then
    echo "FAIL: 完整 image ref 應原樣採用（得到 ${got3}）" >&2; exit 1
  fi

  # --set-env：同名鍵覆寫（含把 valueFrom 換成字面值）、新鍵附加。覆寫 valueFrom 那條
  # 是真陷阱——只塞 value 而留著 valueFrom，kubectl apply 會以「不得同時指定」退件。
  env_spec='{"spec":{"template":{"spec":{"containers":[{"name":"run-golden-eval","image":"r/x:old","env":[{"name":"KEEP","value":"1"},{"name":"_PG_PASS","valueFrom":{"secretKeyRef":{"name":"s","key":"k"}}}]}],"initContainers":[]}}}}'
  env_out=$(printf '%s' "$env_spec" \
    | PIN_IMAGE="" EXTRA_ENV=$'REGULATIONS_ADAPTIVE_RAG_V2_ENABLED=true\x1f_PG_PASS=literal\x1f' \
      python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.run_golden_eval" 2>/dev/null)
  got5=$(printf '%s' "$env_out" | python3 -c "
import json, sys
env = {e['name']: e for e in json.load(sys.stdin)['spec']['template']['spec']['containers'][0]['env']}
print('|'.join([
    env['REGULATIONS_ADAPTIVE_RAG_V2_ENABLED']['value'],
    env['KEEP']['value'],
    env['_PG_PASS'].get('value', ''),
    'valueFrom' in env['_PG_PASS'] and 'LEFTOVER' or 'cleared',
]))
")
  if [[ "$got5" != "true|1|literal|cleared" ]]; then
    echo "FAIL: --set-env 注入不正確（got: ${got5}）" >&2
    exit 1
  fi
  echo "PASS: --set-env 新鍵附加、同名鍵覆寫、valueFrom 被清掉"

  # ownerReferences：`--from=cronjob` 會把手動 Job 認養給 CronJob controller，摘掉它
  # 才不會在 CronJob 被重新套用時連同正在跑的一起被級聯刪除。失效同樣是**靜默**的
  # ——Job 照建照跑，直到某次無關的部署動作把它抹掉，而且事件裡看不出是誰做的。
  owned_job='{"metadata":{"name":"x","ownerReferences":[{"apiVersion":"batch/v1",
"kind":"CronJob","name":"chepb-run-golden-eval","uid":"u","controller":true}]},
"spec":{"template":{"spec":{"containers":[{"name":"run-golden-eval",
"image":"registry.example.com/ns/backend:bk-OLD","env":[]}],"initContainers":[]}}}}'

  owner_out=$(printf '%s' "$owned_job" \
    | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.run_golden_eval" 2>/dev/null)
  got4=$(printf '%s' "$owner_out" | python3 -c "
import json,sys
print(json.load(sys.stdin)['metadata'].get('ownerReferences','<absent>'))")
  if [[ "$got4" != "<absent>" ]]; then
    echo "FAIL: Job 仍掛著 CronJob ownerReferences（得到 ${got4}）" >&2; exit 1
  fi

  # 摘掉 owner 的同時必須補 activeDeadlineSeconds 上限，否則准入（D15）會拒絕這個 Job。
  got5=$(printf '%s' "$owner_out" | python3 -c "
import json,sys
print(json.load(sys.stdin)['spec'].get('activeDeadlineSeconds','<absent>'))")
  if [[ "$got5" != "604800" ]]; then
    echo "FAIL: 無 owner 的 Job 應帶 activeDeadlineSeconds=604800（得到 ${got5}）" >&2; exit 1
  fi

  # metadata 不存在時不得炸——真實 kubectl 輸出一定有，但這個假設值不起 exit 1 的代價。
  if ! printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.run_golden_eval" >/dev/null 2>&1; then
    echo "FAIL: spec 缺 metadata 時 SPEC_BUILDER_PY 不應失敗" >&2; exit 1
  fi

  # --measure-classify 與全量模式吃同一份題庫，命令覆寫的條件因此**只能**看 CLI 而不是題庫
  # （曾經看檔名，這個模式整個落空、靜默跑成全量）。這條鎖住「條件看 CLI」與「不傳題庫旗標，
  # 用映像內預設」兩件事。
  measure_out=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.measure_classify_accuracy" 2>/dev/null)
  got5=$(printf '%s' "$measure_out" | python3 -c "
import json,sys
c=json.load(sys.stdin)['spec']['template']['spec']['containers'][0]['command']
print(c[2].splitlines()[0])")
  case "$got5" in
    "python -m chepb.cli.measure_classify_accuracy --output /eval-output/report.json"*) ;;
    *) echo "FAIL: --measure-classify 未正確覆寫容器命令（得到 ${got5}）" >&2; exit 1 ;;
  esac

  # --overlay-file：掛載失敗是靜默的（subPath 打錯只會讓容器照跑原檔），所以容器端
  # 必須自己比對 sha256。這條鎖住三件事：volume／volumeMount 有被加上、期望 sha 有經
  # env 傳進去、guard 有被前置到命令最前面（在 eval 真正開跑之前）。
  overlay_out=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="" OVERLAY_CONFIGMAP="cm1" \
      OVERLAY_JSON='[{"path":"/app/src/x.py","key":"overlay0","sha256":"deadbeef"},{"path":"/app/src/y.py","key":"overlay1","sha256":"cafe"}]' \
      python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.measure_classify_accuracy" 2>/dev/null)
  got6=$(printf '%s' "$overlay_out" | python3 -c "
import json,sys
sp=json.load(sys.stdin)['spec']['template']['spec']
c=sp['containers'][0]
vol=[v['name'] for v in sp.get('volumes',[])]
vm=[(m['name'],m.get('mountPath'),m.get('subPath')) for m in c.get('volumeMounts',[])]
env={e['name']:e.get('value') for e in c.get('env',[])}
first=c['command'][2].splitlines()[0]
ok = ('overlay-src' in vol
      and ('overlay-src','/app/src/x.py','overlay0') in vm
      and ('overlay-src','/app/src/y.py','overlay1') in vm
      and 'deadbeef' in (env.get('OVERLAY_MANIFEST') or '')
      and 'cafe' in (env.get('OVERLAY_MANIFEST') or '')
      and 'hashlib' in first)
print('OK' if ok else f'BAD vol={vol} vm={vm} man={env.get(\"OVERLAY_MANIFEST\")} first={first[:60]}')")
  if [[ "$got6" != "OK" ]]; then
    echo "FAIL: --overlay-file 的 spec 修補不正確（${got6}）" >&2; exit 1
  fi

  # 不帶 --overlay-file 時完全不得動 volumes／command。
  no_overlay=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="" OVERLAY_JSON="" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.measure_classify_accuracy" 2>/dev/null)
  got7=$(printf '%s' "$no_overlay" | python3 -c "
import json,sys
sp=json.load(sys.stdin)['spec']['template']['spec']
print('OK' if not sp.get('volumes') and 'OVERLAY_MANIFEST' not in sp['containers'][0]['command'][2] else 'BAD')")
  if [[ "$got7" != "OK" ]]; then
    echo "FAIL: 未指定 --overlay-file 時不得注入 volume/guard（得到 ${got7}）" >&2; exit 1
  fi

  # 其餘模式（--kg-ab／--smart-query-answer／--petition-assignment）：容器命令整段換成該 CLI，
  # 一律不傳題庫旗標（用映像內預設），輸出寫到 /eval-output。
  kg_cites_out=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" " --repeat 2" \
        "chepb.cli.run_kg_extraction_ab cites" 2>/dev/null)
  got8=$(printf '%s' "$kg_cites_out" | python3 -c "
import json,sys
d=json.load(sys.stdin)
first=d['spec']['template']['spec']['containers'][0]['command'][2].splitlines()[0]
print('OK' if first.startswith('python -m chepb.cli.run_kg_extraction_ab cites --output /eval-output/report.json') else f'BAD first={first}')")
  if [[ "$got8" != "OK" ]]; then
    echo "FAIL: --kg-ab cites 的 spec 修補不正確（${got8}）" >&2; exit 1
  fi

  kg_ps_out=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "" \
        "chepb.cli.run_kg_extraction_ab penalty-span" 2>/dev/null)
  got9=$(printf '%s' "$kg_ps_out" | python3 -c "
import json,sys
first=json.load(sys.stdin)['spec']['template']['spec']['containers'][0]['command'][2].splitlines()[0]
print('OK' if first.startswith('python -m chepb.cli.run_kg_extraction_ab penalty-span --output /eval-output/report.json') and '--golden-set' not in first else f'BAD first={first}')")
  if [[ "$got9" != "OK" ]]; then
    echo "FAIL: --kg-ab penalty-span 的 spec 修補不正確（${got9}）" >&2; exit 1
  fi

  sq_out=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "--arm-label control --round-label r1" \
        "chepb.cli.run_smart_query_answer_eval" 2>/dev/null)
  got10=$(printf '%s' "$sq_out" | python3 -c "
import json,sys
sp=json.load(sys.stdin)['spec']['template']['spec']
first=sp['containers'][0]['command'][2].splitlines()[0]
env={e['name']:e['value'] for e in sp['containers'][0].get('env',[])}
ok = ('python -m chepb.cli.run_smart_query_answer_eval --output /eval-output/report.json' in first
      and '--cases' not in first
      and env.get('EVAL_EXTRA_ARGS')=='--arm-label control --round-label r1')
print('OK' if ok else f'BAD first={first} env={env}')")
  if [[ "$got10" != "OK" ]]; then
    echo "FAIL: --smart-query-answer 的 spec 修補不正確（${got10}）" >&2; exit 1
  fi

  pa_out=$(printf '%s' "$fake_cronjob_job" \
    | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "--item-id trap-01" \
        "chepb.cli.run_petition_assignment_eval" 2>/dev/null)
  got11=$(printf '%s' "$pa_out" | python3 -c "
import json,sys
sp=json.load(sys.stdin)['spec']['template']['spec']
first=sp['containers'][0]['command'][2].splitlines()[0]
env={e['name']:e['value'] for e in sp['containers'][0].get('env',[])}
ok = ('python -m chepb.cli.run_petition_assignment_eval --output /eval-output/report.json' in first
      and '--cases' not in first
      and env.get('EVAL_EXTRA_ARGS')=='--item-id trap-01')
print('OK' if ok else f'BAD first={first} env={env}')")
  if [[ "$got11" != "OK" ]]; then
    echo "FAIL: --petition-assignment 的 spec 修補不正確（${got11}）" >&2; exit 1
  fi

  # 舊版 CronJob（還帶 wait-for-golden-set init container）：ArgoCD 尚未同步時，--from=cronjob 會繼承
  # 一個無限等待的 init container，Job 卡在 Init 直到有人發現。必須在建 Job 前擋下（exit 9）。
  legacy_job='{"spec":{"template":{"spec":{"containers":[{"name":"run-golden-eval",
"image":"r/x:old","env":[]}],"initContainers":[{"name":"wait-for-postgres","command":["true"]},
{"name":"wait-for-golden-set","command":["python3","-c","pass"],"env":[]}]}}}}'
  legacy_err=$(printf '%s' "$legacy_job" \
    | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.run_golden_eval" 2>&1 >/dev/null) && legacy_rc=0 || legacy_rc=$?
  if [[ $legacy_rc -ne 9 || "$legacy_err" != *"wait-for-golden-set"* ]]; then
    echo "FAIL: 舊版 CronJob（含 wait-for-golden-set）應以 exit 9 擋下（rc=$legacy_rc err=${legacy_err}）" >&2; exit 1
  fi

  # 手動 Job 預設關掉 nightly 旗標；--persist 不關任何一個；--require-heldout 明示時保留。
  p_default=$(golden_profile_args "" "")
  p_heldout=$(golden_profile_args "" "1")
  p_persist=$(golden_profile_args "1" "")
  if [[ "$p_default" != " --no-persist --no-fail-on-regression --no-checkpoint-progress --no-require-heldout" \
     || "$p_heldout" != " --no-persist --no-fail-on-regression --no-checkpoint-progress --require-heldout" \
     || -n "$p_persist" ]]; then
    echo "FAIL: golden_profile_args 輸出不符（default='$p_default' heldout='$p_heldout' persist='$p_persist'）" >&2; exit 1
  fi
  # CLI 端「--no-* 蓋過 CronJob 命令前面的 nightly 旗標」由 backend 單元測試用真的 parser 驗
  # （tests/unit/cli/test_run_golden_eval_persist.py::test_the_cronjob_flags_can_be_turned_off_again_for_manual_runs）。
  echo "PASS: 手動 Job 預設關掉 --persist／--fail-on-regression／--require-heldout，--persist 不關任何一個"

  echo "PASS: --image 釘死／未指定不改動／完整 ref 原樣採用，三者皆正確"
  echo "PASS: 手動 Job 摘除 CronJob ownerReferences，且 metadata 缺席時不失敗"

  # backoffLimit：只有帶逐題進度的執行（nightly 形狀、手動 --persist）保留 CronJob 的重試，其餘一律 0。
  retry_job='{"spec":{"backoffLimit":2,"template":{"spec":{"containers":[{"name":"run-golden-eval",
"image":"registry.example.com/ns/backend:bk-OLD","env":[]}],"initContainers":[]}}}}'
  bo_nightly=$(printf '%s' "$retry_job" | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.run_golden_eval" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['spec']['backoffLimit'])")
  bo_manual=$(printf '%s' "$retry_job" | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "$(golden_profile_args "" "")" "chepb.cli.run_golden_eval" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['spec']['backoffLimit'])")
  bo_other=$(printf '%s' "$retry_job" | PIN_IMAGE="" python3 -c "$SPEC_BUILDER_PY" "" "chepb.cli.measure_classify_accuracy" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['spec']['backoffLimit'])")
  if [[ "$bo_nightly" != "2" || "$bo_manual" != "0" || "$bo_other" != "0" ]]; then
    echo "FAIL: backoffLimit 應為 nightly/--persist=2、手動=0、其他 CLI=0（得到 $bo_nightly/$bo_manual/$bo_other）" >&2; exit 1
  fi
  echo "PASS: 有逐題進度的執行保留重試，手動與其他 CLI 模式的 Job 不重試"
  echo "PASS: --measure-classify 在題庫檔名與全量模式相同時仍正確換掉容器命令"
  echo "PASS: --overlay-file 多檔掛載 volume／subPath／期望 sha 與前置 guard 皆正確，未指定時不注入"
  echo "PASS: --kg-ab／--smart-query-answer／--petition-assignment 換掉容器命令、不傳題庫旗標、輸出寫 /eval-output"
  echo "PASS: 舊版 CronJob（含 wait-for-golden-set init container）在建 Job 前被擋下"

  # 送 Job 前的磁碟餘裕檢查：用假 kubectl 餵 imagefs 可用比例與 DiskPressure，驗證放行／拒絕／
  # 無法判斷（fail closed）三種結果，以及門檻確實取自告警規則檔（不是本檔手填）。
  guard_tmp=$(mktemp -d)
  trap 'rm -rf "$guard_tmp"' EXIT
  cat > "$guard_tmp/kubectl" <<'FAKE_KUBECTL_EOF'
#!/usr/bin/env bash
[[ -n "${FAKE_FAIL:-}" ]] && { echo "forbidden" >&2; exit 1; }
args="$*"
if [[ "$args" == *"get nodes -o json"* ]]; then
  printf '{"items":[{"metadata":{"name":"n1"},"status":{"conditions":[{"type":"Ready","status":"True"},{"type":"DiskPressure","status":"%s"}]}}]}' "${FAKE_PRESSURE:-False}"
elif [[ "$args" == *"proxy/stats/summary"* ]]; then
  python3 -c "import json,os; r=float(os.environ.get('FAKE_RATIO','0.5')); print(json.dumps({'node':{'runtime':{'imageFs':{'availableBytes':int(r*1000),'capacityBytes':1000}}}}))"
else
  echo "unexpected kubectl call: $args" >&2; exit 2
fi
FAKE_KUBECTL_EOF
  chmod +x "$guard_tmp/kubectl"
  rules_file="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../apps/base/alerts/chepb-alerts.yaml"
  run_guard() { KUBECTL="$guard_tmp/kubectl" KUBE_CONTEXT=fake python3 -c "$DISK_GUARD_PY" "${1:-$rules_file}" 2>&1; }

  out=$(FAKE_RATIO=0.50 run_guard); rc=$?
  if [[ $rc -ne 0 || "$out" != *"門檻 35%"* ]]; then
    echo "FAIL: 可用 50% 應放行，且門檻應讀自告警規則檔的 35%（rc=$rc out=${out}）" >&2; exit 1
  fi
  out=$(FAKE_RATIO=0.30 run_guard) && rc=0 || rc=$?
  if [[ $rc -ne 3 || "$out" != *"低於門檻 35%"* ]]; then
    echo "FAIL: 可用 30% 應以 exit 3 拒絕（rc=$rc out=${out}）" >&2; exit 1
  fi
  out=$(FAKE_RATIO=0.50 FAKE_PRESSURE=True run_guard) && rc=0 || rc=$?
  if [[ $rc -ne 3 || "$out" != *"DiskPressure"* ]]; then
    echo "FAIL: 有 DiskPressure 即使比例夠也應拒絕（rc=$rc out=${out}）" >&2; exit 1
  fi
  out=$(FAKE_FAIL=1 run_guard) && rc=0 || rc=$?
  if [[ $rc -ne 4 ]]; then
    echo "FAIL: 讀不到節點資料時應 fail closed（exit 4），得到 rc=$rc" >&2; exit 1
  fi
  out=$(run_guard /nonexistent/rules.yaml) && rc=0 || rc=$?
  if [[ $rc -ne 4 ]]; then
    echo "FAIL: 讀不到門檻來源時應 fail closed（exit 4），得到 rc=$rc" >&2; exit 1
  fi
  echo "PASS: 磁碟餘裕檢查：門檻取自告警規則、50% 放行、30% 與 DiskPressure 拒絕、讀不到資料時 fail closed"
  exit 0
fi

# 復原模式：`kubectl logs` 讀不到報告時，從節點上的 CRI 格式 log 還原（stdin → stdout）。
# 復原指令由取報告失敗的錯誤訊息印出，這裡只負責解碼與夾出報告。
if [[ "${1:-}" == "--extract-cri-log" ]]; then
  recovered=$(_cri_log_to_text | _extract_report)
  if [[ -z "$recovered" ]]; then
    echo "ERROR: 輸入裡沒有完整的報告（缺 START／END marker，或 log 不是 CRI 格式）。" >&2
    exit 1
  fi
  printf '%s' "$recovered"
  exit 0
fi

NS="${NAMESPACE:-chepb-staging}"
CRONJOB=chepb-run-golden-eval
CONTEXT="${KUBE_CONTEXT:-default}"

# 題庫隨映像出貨，本機只需要同一棵樹裡的那份來數題數（進度分母）。實際跑的是**映像內**的版本：
# 用 --image 釘同一個映像、或 --overlay-file 換成本機檔案時，這個題數可能與實際不同，以報告為準。
APP_ROOT="${APP_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
GOLDEN_SETS_DIR="${APP_ROOT}/backend/src/chepb/cli/golden_sets"

JOB=""
ITEMS=""
NO_GATE=""
REPEAT=""
CONCURRENCY=""
RERUN_INFRA=""
KEEP_JOB=""
# --require-heldout／--no-heldout：只轉給全量 run_golden_eval（見檔頭「題庫與 held-out 封存集」）。
REQUIRE_HELDOUT=""
NO_HELDOUT=""
# --persist：手動產生一筆正式基線（與 nightly 同組旗標，見檔頭與 golden_profile_args）。
PERSIST=""
# --intent：改跑智慧對話式查詢意圖分類器題庫（chepb.cli.run_intent_classifier_eval）。
# 沿用本腳本既有的整套 Job 生命週期（--from=cronjob 建 Job、停滯偵測輪詢、marker 夾報告），
# 只換容器內要跑的 CLI——那支 eval 只需要 LLM 連線，不碰 embedding，題庫隨映像出貨。
INTENT_MODE=""
# --smart-query-answer：見檔頭同名段。只換題庫與容器內要跑的 CLI，其餘沿用 --intent 那一套 Job 生命週期。
SQ_ANSWER_MODE=""
# --petition-assignment：見檔頭同名段。同樣只換題庫與容器內要跑的 CLI。
ASSIGN_MODE=""
SQ_ARM_LABEL=""
SQ_ROUND_LABEL=""
# --dump-contexts：把每題送進生成的候選清單寫進報告（離線量提示詞 token）。只適用 --smart-query-answer。
SQ_DUMP_CONTEXTS=""
# --measure-classify：改跑 chepb.cli.measure_classify_accuracy——只跑 classify_and_extract
# 這一個真 node 的單次 LLM 呼叫，用 golden set 既有的 expected_answer_type 判分。
# 題庫與全量模式同一份 golden-eval.yaml，差別只在容器內跑哪支模組。
#
# 為什麼需要它：`ClassifyAndExtractOutput` 的欄位增刪視同行為變更（見 backend/AGENTS.md
# 「LLM structured-output schema 是受控介面」），而全量端到端一輪約 80 分鐘、逐題 verdict 的
# run-to-run 變異又大到單輪對單輪讀不出小位移（見上方 --repeat 段）。schema 形狀的因果
# 效應發生在分類節點本身，這支工具直接量那一層，一輪約十餘分鐘，兩臂各重跑三次是可行的。
MEASURE_MODE=""
# --measure-subsumption：改跑 chepb.cli.measure_subsumption_verdict——量涵攝判定準確率，
# 題庫是映像內的 subsumption-perturbation-golden-set-v1.yaml（見檔頭「--measure-subsumption」段）。
MEASURE_SUBSUMPTION_MODE=""
# --overlay-file LOCAL:CONTAINER_PATH：用本機檔案覆蓋映像內的單一路徑（見 SPEC_BUILDER_PY
# 內同名段落的完整理由）。做未合併分支的對照組時，兩臂都帶這個旗標、只換 LOCAL 檔案內容，
# 讓「有沒有經過覆蓋機制」不成為兩臂之間的差異。
OVERLAY_SPECS=()
# --image：把 Job 的 backend 映像釘死成指定 tag。
#
# 為什麼需要：`kubectl create job --from=cronjob` 取的是 CronJob **當下**的映像，而 main
# 每十幾分鐘就部署一次。多組對照若各自在不同時間點建立 Job，各組會靜默釘到不同版本，
# 位移就分不出是受測設定造成的還是程式碼差異造成的——2026-09-02 實測：一次六組的
# reserve 掃描橫跨四個 git commit（3b4c4ae9／7b4bf0df／a9063578／56c1fa01），整輪作廢。
#
# 報告的 provenance 已經記 git_commit，事後**偵測**得到；缺的是事前**預防**的手段。
# 多組對照一律先取一次 tag、四組都帶同一個值。單組執行不需要它，維持原行為。
IMAGE=""
# --set-env KEY=VALUE（可重複）：只在這一次性 Job 的主容器上覆寫環境變數。
#
# 用途是 feature-flag 對照：chepb-regulations-flags 這份 ConfigMap 同時被
# chepb-backend Deployment envFrom 進去，改它會把整個 staging 的行為一起換掉，
# 對照組就不再是「其他條件不變」。加在 Job 自己的 env 上則只影響這一次執行
# （env 在 envFrom 之後生效，同名鍵會贏）。
#
#   TAG=$(kubectl -n chepb-staging get deploy chepb-backend \
#           -o jsonpath='{.spec.template.spec.containers[0].image}' | sed 's/.*://')
#   scripts/ops/run-golden-eval.sh --image "$TAG" --job v2-off --items ... --no-gate
#   scripts/ops/run-golden-eval.sh --image "$TAG" --job v2-on  --items ... --no-gate \
#     --set-env REGULATIONS_ADAPTIVE_RAG_V2_ENABLED=true
SET_ENV=()
# --ignore-disk-guard：略過送 Job 前的磁碟餘裕檢查（見檔頭）。
IGNORE_DISK_GUARD=""
# --kg-ab MODE／--arm-b-template NAME=LOCAL／--kg-ab-arg ARG：見檔頭「--kg-ab」段。
KG_AB_MODE=""
ARM_B_SPECS=()
KG_AB_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --items)    ITEMS="$2"; shift 2 ;;
    --no-gate)  NO_GATE="1"; shift ;;
    --repeat)   REPEAT="$2"; shift 2 ;;
    --concurrency) CONCURRENCY="$2"; shift 2 ;;
    --rerun-infra-degraded) RERUN_INFRA="$2"; shift 2 ;;
    --keep-job) KEEP_JOB="1"; shift ;;
    --require-heldout) REQUIRE_HELDOUT="1"; shift ;;
    --no-heldout) NO_HELDOUT="1"; shift ;;
    --persist) PERSIST="1"; shift ;;
    --intent)   INTENT_MODE="1"; shift ;;
    --smart-query-answer) SQ_ANSWER_MODE="1"; shift ;;
    --petition-assignment) ASSIGN_MODE="1"; shift ;;
    --arm)      SQ_ARM_LABEL="$2"; shift 2 ;;
    --round)    SQ_ROUND_LABEL="$2"; shift 2 ;;
    --dump-contexts) SQ_DUMP_CONTEXTS="1"; shift ;;
    --measure-classify) MEASURE_MODE="1"; shift ;;
    --measure-subsumption) MEASURE_SUBSUMPTION_MODE="1"; shift ;;
    --job)      JOB="$2"; shift 2 ;;
    --image)    IMAGE="$2"; shift 2 ;;
    --set-env)
      [[ "$2" == *=* ]] || { echo "ERROR: --set-env 需要 KEY=VALUE 形式，收到 '$2'" >&2; exit 1; }
      SET_ENV+=("$2"); shift 2 ;;
    --overlay-file) OVERLAY_SPECS+=("$2"); shift 2 ;;
    --ignore-disk-guard) IGNORE_DISK_GUARD="1"; shift ;;
    --kg-ab)    KG_AB_MODE="$2"; shift 2 ;;
    --arm-b-template) ARM_B_SPECS+=("$2"); shift 2 ;;
    --kg-ab-arg) KG_AB_ARGS+=("$2"); shift 2 ;;
    -h|--help)  sed -n '2,30p' "$0"; exit 0 ;;
    *) echo "ERROR: 未知參數 $1" >&2; exit 1 ;;
  esac
done

_measure_modes_set=0
for _m in "$INTENT_MODE" "$MEASURE_MODE" "$MEASURE_SUBSUMPTION_MODE" "$SQ_ANSWER_MODE" "$ASSIGN_MODE"; do
  [[ -n "$_m" ]] && _measure_modes_set=$((_measure_modes_set + 1))
done
if (( _measure_modes_set > 1 )); then
  echo "ERROR: --intent／--measure-classify／--measure-subsumption／--smart-query-answer／--petition-assignment 互斥（各跑不同題庫的不同 CLI）。" >&2
  exit 1
fi
if [[ -n "$KG_AB_MODE" && ( -n "$INTENT_MODE" || -n "$MEASURE_MODE" || -n "$MEASURE_SUBSUMPTION_MODE" || -n "$SQ_ANSWER_MODE" || -n "$ASSIGN_MODE" ) ]]; then
  echo "ERROR: --kg-ab 與 --intent／--measure-classify／--measure-subsumption／--smart-query-answer／--petition-assignment 互斥。" >&2
  exit 1
fi
if [[ -n "$REQUIRE_HELDOUT" && -n "$NO_HELDOUT" ]]; then
  echo "ERROR: --require-heldout 與 --no-heldout 互斥。" >&2
  exit 1
fi
if [[ -z "$SQ_ANSWER_MODE" && ( -n "$SQ_ARM_LABEL" || -n "$SQ_ROUND_LABEL" || -n "$SQ_DUMP_CONTEXTS" ) ]]; then
  echo "ERROR: --arm／--round／--dump-contexts 只適用於 --smart-query-answer。" >&2
  exit 1
fi
if [[ -z "$KG_AB_MODE" ]] && (( ${#ARM_B_SPECS[@]} + ${#KG_AB_ARGS[@]} > 0 )); then
  echo "ERROR: --arm-b-template／--kg-ab-arg 只適用於 --kg-ab。" >&2
  exit 1
fi

KG_AB_TEMPLATE=""
if [[ -n "$KG_AB_MODE" ]]; then
  if [[ -n "$ITEMS" || -n "$NO_GATE" ]]; then
    echo "ERROR: --items／--no-gate 不適用於 --kg-ab（樣本選擇改用 --kg-ab-arg 傳給 CLI）。" >&2
    exit 1
  fi
  case "$KG_AB_MODE" in
    cites)
      EVAL_CLI="chepb.cli.run_kg_extraction_ab cites"
      GOLDEN_SET=""   # 樣本由 CLI 在叢集內從 reg.articles 抽，沒有題庫檔
      KG_AB_TEMPLATE="cites_extraction"
      ;;
    penalty-span|penalty-span-baseline)
      EVAL_CLI="chepb.cli.run_kg_extraction_ab penalty-span"
      GOLDEN_SET="${GOLDEN_SETS_DIR}/penalty-span-golden-set-v1.yaml"
      KG_AB_TEMPLATE="interpretation_penalty_span"
      ;;
    *)
      echo "ERROR: --kg-ab 需為 cites／penalty-span／penalty-span-baseline，收到：${KG_AB_MODE}" >&2
      exit 1
      ;;
  esac
  if [[ "$KG_AB_MODE" == "penalty-span-baseline" ]] && { (( ${#ARM_B_SPECS[@]} > 0 )) || [[ -n "$REPEAT" ]]; }; then
    echo "ERROR: penalty-span-baseline 不呼叫 LLM，不接受 --arm-b-template／--repeat。" >&2
    exit 1
  fi
  if (( ${#ARM_B_SPECS[@]} > 1 )); then
    echo "ERROR: --arm-b-template 只能給一個（每種模式只有一份模板）。" >&2
    exit 1
  fi
  [[ -z "$JOB" ]] && JOB="kg-ab-${KG_AB_MODE}-$(date +%Y%m%d-%H%M%S)"
fi

if [[ -n "$KG_AB_MODE" ]]; then
  :
elif [[ -n "$INTENT_MODE" ]]; then
  EVAL_CLI="chepb.cli.run_intent_classifier_eval"
  GOLDEN_SET="${GOLDEN_SETS_DIR}/intent-cases.yaml"
  [[ -z "$JOB" ]] && JOB="intent-eval-$(date +%Y%m%d-%H%M%S)"
  if [[ -n "$NO_GATE" ]]; then
    echo "ERROR: --no-gate 不適用於 --intent（該 CLI 沒有分桶門檻）" >&2
    exit 1
  fi
  if [[ -n "$REPEAT" ]]; then
    echo "ERROR: --repeat 不適用於 --intent（該 CLI 沒有這個參數）" >&2
    exit 1
  fi
elif [[ -n "$SQ_ANSWER_MODE" ]]; then
  EVAL_CLI="chepb.cli.run_smart_query_answer_eval"
  GOLDEN_SET="${GOLDEN_SETS_DIR}/smart-query-answer-cases.yaml"
  [[ -z "$JOB" ]] && JOB="sq-answer-eval-$(date +%Y%m%d-%H%M%S)"
  # 沒有分桶門檻（門檻是兩臂比較的結果，由 --compare 判定）；多輪各建一個 Job，見檔頭。
  if [[ -n "$NO_GATE" ]]; then
    echo "ERROR: --no-gate 不適用於 --smart-query-answer（量測本身不判門檻）" >&2
    exit 1
  fi
  if [[ -n "$REPEAT" ]]; then
    echo "ERROR: --repeat 不適用於 --smart-query-answer：同一 Job 內重跑量到的是上游快取；" >&2
    echo "       要多輪請各建一個 Job，並用 --set-env LLM_UPSTREAM_CACHE_NONCE=<新值> 換快取鍵。" >&2
    exit 1
  fi
  if ! printf '%s\n' "${SET_ENV[@]:-}" | grep -q '^LLM_UPSTREAM_CACHE_NONCE='; then
    echo "WARN: 沒有帶 --set-env LLM_UPSTREAM_CACHE_NONCE=<值>：這一輪會與其他沒帶的輪次共用上游快取，" >&2
    echo "      多輪比較時彼此不是獨立樣本。" >&2
  fi
elif [[ -n "$ASSIGN_MODE" ]]; then
  EVAL_CLI="chepb.cli.run_petition_assignment_eval"
  GOLDEN_SET="${GOLDEN_SETS_DIR}/petition-assignment-cases.yaml"
  [[ -z "$JOB" ]] && JOB="petition-assignment-eval-$(date +%Y%m%d-%H%M%S)"
  if [[ -n "$NO_GATE" ]]; then
    echo "ERROR: --no-gate 不適用於 --petition-assignment（該 CLI 沒有門檻）" >&2
    exit 1
  fi
  if [[ -n "$REPEAT" ]]; then
    echo "ERROR: --repeat 不適用於 --petition-assignment：同一 Job 內重跑量到的是上游快取；" >&2
    echo "       要多輪請各建一個 Job，並用 --set-env LLM_UPSTREAM_CACHE_NONCE=<新值> 換快取鍵。" >&2
    exit 1
  fi
  if ! printf '%s\n' "${SET_ENV[@]:-}" | grep -q '^LLM_UPSTREAM_CACHE_NONCE='; then
    echo "WARN: 沒有帶 --set-env LLM_UPSTREAM_CACHE_NONCE=<值>：這一輪會與其他沒帶的輪次共用上游快取，" >&2
    echo "      多輪比較時彼此不是獨立樣本。" >&2
  fi
elif [[ -n "$MEASURE_MODE" ]]; then
  EVAL_CLI="chepb.cli.measure_classify_accuracy"
  GOLDEN_SET="${GOLDEN_SETS_DIR}/regulations-golden-eval.yaml"
  [[ -z "$JOB" ]] && JOB="measure-classify-$(date +%Y%m%d-%H%M%S)"
  # 這支 CLI 沒有分桶門檻、也沒有 --repeat（要多輪就建多個 Job，跨時間點的獨立樣本
  # 比同一輪內重跑更能反映真實的 run-to-run 變異）。
  if [[ -n "$NO_GATE" ]]; then
    echo "ERROR: --no-gate 不適用於 --measure-classify（該 CLI 沒有分桶門檻）" >&2
    exit 1
  fi
  if [[ -n "$REPEAT" ]]; then
    echo "ERROR: --repeat 不適用於 --measure-classify（該 CLI 沒有這個參數）；" >&2
    echo "       要多輪請分別建立多個 Job，用 --job 區分名稱。" >&2
    exit 1
  fi
elif [[ -n "$MEASURE_SUBSUMPTION_MODE" ]]; then
  EVAL_CLI="chepb.cli.measure_subsumption_verdict"
  GOLDEN_SET="${GOLDEN_SETS_DIR}/subsumption-perturbation-golden-set-v1.yaml"
  [[ -z "$JOB" ]] && JOB="measure-subsumption-$(date +%Y%m%d-%H%M%S)"
  # 同 --measure-classify：沒有分桶門檻、沒有 --repeat（多輪建多個 Job）。
  if [[ -n "$NO_GATE" ]]; then
    echo "ERROR: --no-gate 不適用於 --measure-subsumption（該 CLI 沒有分桶門檻）" >&2
    exit 1
  fi
  if [[ -n "$REPEAT" ]]; then
    echo "ERROR: --repeat 不適用於 --measure-subsumption（該 CLI 沒有這個參數）；" >&2
    echo "       要多輪請分別建立多個 Job，用 --job 區分名稱。" >&2
    exit 1
  fi
else
  EVAL_CLI="chepb.cli.run_golden_eval"
  GOLDEN_SET="${GOLDEN_SETS_DIR}/regulations-golden-eval.yaml"
  [[ -z "$JOB" ]] && JOB="golden-eval-$(date +%Y%m%d-%H%M%S)"
  # 例行全量一律套門檻。理由與 --no-gate 的正當用途見檔頭「--no-gate」段。
  if [[ -n "$NO_GATE" && -z "$ITEMS" ]]; then
    echo "ERROR: --no-gate 只允許與 --items 併用（窄集合除錯）。" >&2
    echo "       全量執行不得停用門檻——門檻已依實測基線校準成地板，讓它判定才是重點。" >&2
    echo "       要看通過率不需要這個旗標：分桶數字本來就在 report.json，--no-gate 只改 exit code。" >&2
    exit 1
  fi
fi

if [[ -n "$REPEAT" && ! "$REPEAT" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: --repeat 需為正整數，收到：${REPEAT}" >&2
  exit 1
fi
if [[ -n "$CONCURRENCY$RERUN_INFRA$REQUIRE_HELDOUT$NO_HELDOUT$PERSIST" && "$EVAL_CLI" != "chepb.cli.run_golden_eval" ]]; then
  echo "ERROR: --concurrency／--rerun-infra-degraded／--require-heldout／--no-heldout／--persist 只適用於全量 golden eval 模式。" >&2
  exit 1
fi
if [[ -n "$PERSIST" ]]; then
  # 與 CLI 自己的檢查（run_golden_eval 的 _parse_args）一致，只是在建 Job 前就擋下，不必等 Pod 起來才報錯。
  _persist_conflicts=""
  [[ -n "$ITEMS" ]] && _persist_conflicts="$_persist_conflicts --items"
  [[ -n "$NO_GATE" ]] && _persist_conflicts="$_persist_conflicts --no-gate"
  [[ -n "$REPEAT" && "$REPEAT" != "1" ]] && _persist_conflicts="$_persist_conflicts --repeat"
  [[ -n "$NO_HELDOUT" ]] && _persist_conflicts="$_persist_conflicts --no-heldout"
  if [[ -n "$_persist_conflicts" ]]; then
    echo "ERROR: --persist 只適用全量執行（與 nightly 同組旗標，含 --require-heldout），不得與${_persist_conflicts} 併用。" >&2
    exit 1
  fi
fi
if [[ -n "$REQUIRE_HELDOUT" && -n "$ITEMS" ]]; then
  echo "ERROR: --require-heldout 不能與 --items 併用：窄集合除錯不跑封存集，要求它必跑自相矛盾。" >&2
  exit 1
fi
if [[ -n "$CONCURRENCY" && ! "$CONCURRENCY" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: --concurrency 需為正整數，收到：${CONCURRENCY}" >&2
  exit 1
fi
if [[ -n "$RERUN_INFRA" && ! "$RERUN_INFRA" =~ ^[0-9]+$ ]]; then
  echo "ERROR: --rerun-infra-degraded 需為非負整數，收到：${RERUN_INFRA}" >&2
  exit 1
fi

if [[ -n "$GOLDEN_SET" ]]; then
  if [[ ! -f "$GOLDEN_SET" ]]; then
    echo "NOTE: 本機沒有題庫檔（${GOLDEN_SET}）；題庫隨映像出貨，進度分母以 ? 顯示，實際題數以報告為準。" >&2
  fi
  ITEM_COUNT=$(_progress_item_count "$GOLDEN_SET" "$ITEMS")
else
  # --kg-ab cites：樣本由 CLI 在叢集內從 reg.articles 抽，沒有題庫。
  GOLDEN_SET="（無：樣本由 CLI 自 reg.articles 分層抽樣）"
  ITEM_COUNT="—"
fi

echo "context : ${CONTEXT}"
echo "ns      : ${NS}"
echo "job     : ${JOB}"
echo "題庫    : ${GOLDEN_SET}（${ITEM_COUNT} 題；實際跑的是映像內的版本）"
[[ -n "$ITEMS" ]]   && echo "限定題目: ${ITEMS}"
[[ -n "$NO_GATE" ]] && echo "門檻    : 停用（--no-gate）"
[[ -n "$REPEAT" ]] && echo "重跑    : 每題 ${REPEAT} 次"
echo ""

K() { kubectl --context "$CONTEXT" -n "$NS" "$@"; }

# 送 Job 前先確認節點磁碟有餘裕（見檔頭）。放在任何會改動叢集的動作之前。
if [[ -n "$IGNORE_DISK_GUARD" ]]; then
  echo "磁碟檢查: 已用 --ignore-disk-guard 略過"
else
  _rules_file="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../apps/base/alerts/chepb-alerts.yaml"
  if ! KUBE_CONTEXT="$CONTEXT" python3 -c "$DISK_GUARD_PY" "$_rules_file"; then
    echo "" >&2
    echo "ERROR: 節點磁碟餘裕不足或無法確認，未建立 Job。先處理磁碟（見 !2523 告警）；" >&2
    echo "       確定要在這種狀態下跑，明示加 --ignore-disk-guard。" >&2
    exit 1
  fi
fi

EXTRA_ARGS=""
[[ -n "$ITEMS" ]] && for i in ${ITEMS//,/ }; do EXTRA_ARGS="$EXTRA_ARGS --item-id $i"; done
[[ -n "$NO_GATE" ]] && EXTRA_ARGS="$EXTRA_ARGS --no-gate"
[[ -n "$REPEAT" ]] && EXTRA_ARGS="$EXTRA_ARGS --repeat $REPEAT"
[[ -n "$CONCURRENCY" ]] && EXTRA_ARGS="$EXTRA_ARGS --concurrency $CONCURRENCY"
[[ -n "$RERUN_INFRA" ]] && EXTRA_ARGS="$EXTRA_ARGS --rerun-infra-degraded $RERUN_INFRA"
[[ -n "$NO_HELDOUT" ]] && EXTRA_ARGS="$EXTRA_ARGS --no-heldout"
# nightly 旗標（--persist／--fail-on-regression／--require-heldout）在 CronJob 命令裡；手動預設關掉，
# --persist 才保留。其他模式的容器命令整段被換掉，沒有這些旗標，也就不加。
[[ "$EVAL_CLI" == "chepb.cli.run_golden_eval" ]] && EXTRA_ARGS="$EXTRA_ARGS$(golden_profile_args "$PERSIST" "$REQUIRE_HELDOUT")"
[[ -n "$SQ_ARM_LABEL" ]] && EXTRA_ARGS="$EXTRA_ARGS --arm-label $SQ_ARM_LABEL"
[[ -n "$SQ_ROUND_LABEL" ]] && EXTRA_ARGS="$EXTRA_ARGS --round-label $SQ_ROUND_LABEL"
[[ -n "$SQ_DUMP_CONTEXTS" ]] && EXTRA_ARGS="$EXTRA_ARGS --dump-contexts"
[[ "$KG_AB_MODE" == "penalty-span-baseline" ]] && EXTRA_ARGS="$EXTRA_ARGS --baseline-stored"
for arg in "${KG_AB_ARGS[@]+"${KG_AB_ARGS[@]}"}"; do
  if [[ "$arg" =~ [[:space:]] ]]; then
    echo "ERROR: --kg-ab-arg 的值不可含空白（收到 '${arg}'）；請拆成多個 --kg-ab-arg。" >&2
    exit 1
  fi
  EXTRA_ARGS="$EXTRA_ARGS $arg"
done
# --arm-b-template：交給 --overlay-file 同一套 ConfigMap＋sha256 guard，但掛到**另一個**路徑——
# 覆蓋映像內的 .j2 等於把臂 A 也換掉。放在 /etc/chepb/ 底下：映像內沒有這個目錄，掛載點
# 由容器執行環境在根檔案系統轉唯讀前建立（rag-config.yaml 隨映像後，不再有先例；首次用本旗標時留意）。
for spec_str in "${ARM_B_SPECS[@]+"${ARM_B_SPECS[@]}"}"; do
  name="${spec_str%%=*}"
  local_template="${spec_str#*=}"
  if [[ "$name" != "$KG_AB_TEMPLATE" ]]; then
    echo "ERROR: --kg-ab ${KG_AB_MODE} 的臂 B 模板名必須是 ${KG_AB_TEMPLATE}，收到：${name}" >&2
    exit 1
  fi
  if [[ ! -f "$local_template" ]]; then
    echo "ERROR: --arm-b-template 的本機檔案不存在：${local_template}" >&2
    exit 1
  fi
  container_template="/etc/chepb/kg-ab-arm-b-${name}.j2"
  OVERLAY_SPECS+=("${local_template}:${container_template}")
  EXTRA_ARGS="$EXTRA_ARGS --arm-b-template ${name}=${container_template}"
done
[[ -n "$KG_AB_MODE" && "$KG_AB_MODE" != "penalty-span-baseline" ]] && echo "比較    : $([[ ${#ARM_B_SPECS[@]} -gt 0 ]] && echo 'A vs B' || echo 'A vs A（雜訊帶）')"

# 叢集裡的 CronJob 是否已同步到支援 GOLDEN_EVAL_EXTRA_ARGS 的版本。
# 沒有的話 --from=cronjob 繼承到的舊 command 會忽略注入的環境變數，靜默跑全量——
# 指定子集卻跑全量是最壞的失敗模式（以為在做兩分鐘除錯，實際燒掉一個多小時叢集資源），
# 故寧可在這裡擋下並說清楚原因。
# 只有全量模式靠這個 env；其餘模式的容器命令由 SPEC_BUILDER_PY 整段覆寫，不經 CronJob 的命令。
if [[ -n "$EXTRA_ARGS" && "$EVAL_CLI" == "chepb.cli.run_golden_eval" ]]; then
  if ! K get cronjob "$CRONJOB" -o jsonpath='{.spec.jobTemplate.spec.template.spec.containers[0].command}' 2>/dev/null \
      | grep -q "GOLDEN_EVAL_EXTRA_ARGS"; then
    echo "ERROR: 叢集中的 CronJob ${CRONJOB} 尚未支援 GOLDEN_EVAL_EXTRA_ARGS。" >&2
    echo "       --items / --no-gate 等參數會被忽略而變成跑全量（約 80 分鐘，2026-10 staging 實測）。" >&2
    echo "       請先讓含該支援的變更合併並經 ArgoCD 同步，再使用這些參數；" >&2
    echo "       若要立即跑全量，請不帶這些參數重新執行。" >&2
    exit 1
  fi
fi

# --from=cronjob/ 繼承完整 pod spec（NP labels、volumes、env、securityContext），
# 不手動維護 YAML，避免與 GitOps 樹裡的定義飄移。
#
# Job 的 pod spec 建立後不可變更（kubectl set env 對已存在的 Job 無效），故一律先以
# --dry-run 產出 YAML、在這裡注入額外參數／映像／環境變數／覆蓋檔，再 apply。
# --overlay-file：把本機檔案做成 ConfigMap，ownerReferences 指向這個 Job——刪 Job（本腳本
# 收尾、TTL 到期、手動中止）時由 k8s 垃圾回收一併刪掉，不靠腳本每條結束路徑各記得刪一次。
# 先前是腳本自己收尾刪：腳本被中斷（Ctrl-C、session 結束）時 Job 由 TTL 清掉，ConfigMap
# 卻永遠留著，ArgoCD 就長期掛著 OrphanedResourceWarning（2026-09-29 兩區共 12 個）。
OVERLAY_CONFIGMAP=""
OVERLAY_JSON=""
if (( ${#OVERLAY_SPECS[@]} > 0 )); then
  OVERLAY_CONFIGMAP="${JOB}-overlay"
  cm_args=()
  entries=()
  idx=0
  for spec_str in "${OVERLAY_SPECS[@]}"; do
    local_path="${spec_str%%:*}"
    cont_path="${spec_str#*:}"
    if [[ -z "$local_path" || -z "$cont_path" || "$cont_path" != /* ]]; then
      echo "ERROR: --overlay-file 需為 LOCAL:/絕對/容器/路徑，收到：${spec_str}" >&2
      exit 1
    fi
    if [[ ! -f "$local_path" ]]; then
      echo "ERROR: --overlay-file 的本機檔案不存在：${local_path}" >&2
      exit 1
    fi
    key="overlay${idx}"
    sha=$(python3 -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" "$local_path")
    cm_args+=(--from-file="${key}=${local_path}")
    entries+=("{\"path\":\"${cont_path}\",\"key\":\"${key}\",\"sha256\":\"${sha}\"}")
    echo "✓ 覆蓋 ${local_path} → ${cont_path}"
    echo "  sha256=${sha}（容器啟動時自行比對，不符即以 exit 9 失敗，不會跑完才發現）"
    idx=$(( idx + 1 ))
  done
  OVERLAY_JSON="[$(IFS=,; echo "${entries[*]}")]"
fi

K create job "$JOB" --from=cronjob/"$CRONJOB" --dry-run=client -o json \
  | PIN_IMAGE="$IMAGE" EXTRA_ENV="$(printf '%s\x1f' "${SET_ENV[@]+"${SET_ENV[@]}"}")" \
    OVERLAY_JSON="$OVERLAY_JSON" OVERLAY_CONFIGMAP="$OVERLAY_CONFIGMAP" \
    python3 -c "$SPEC_BUILDER_PY" "$EXTRA_ARGS" "$EVAL_CLI" \
  | K apply -f - >/dev/null
# ConfigMap 在 Job 之後建：要先有 Job 的 uid 才能掛 ownerReferences。pod 在 ConfigMap
# 出現前只會停在 ContainerCreating 等掛載（kubelet 自動重試），不會失敗。先建 ConfigMap
# 再補 owner 則會留下一段「腳本在兩步之間中斷就成孤兒」的窗口。
if [[ -n "$OVERLAY_CONFIGMAP" ]]; then
  job_uid=$(K get job "$JOB" -o jsonpath='{.metadata.uid}')
  K delete configmap "$OVERLAY_CONFIGMAP" --ignore-not-found >/dev/null 2>&1
  K create configmap "$OVERLAY_CONFIGMAP" "${cm_args[@]}" --dry-run=client -o json \
    | JOB_NAME="$JOB" JOB_UID="$job_uid" python3 -c '
import json, os, sys
cm = json.load(sys.stdin)
cm["metadata"]["ownerReferences"] = [{
    "apiVersion": "batch/v1", "kind": "Job",
    "name": os.environ["JOB_NAME"], "uid": os.environ["JOB_UID"],
}]
json.dump(cm, sys.stdout)' \
    | K create -f - >/dev/null
fi
echo "✓ Job 已建立${EXTRA_ARGS:+（額外參數：${EXTRA_ARGS}）}"
echo "  等待 pod 就緒…"

# pod 就緒等待（init container 跑完、主容器開跑）。這一段的上限可以是固定值——它等的是排程、
# 映像拉取與 wait-for-postgres，與題數無關；真正會隨工作量變動的是後面的評估階段，那裡改用
# 進度停滯偵測。上限取 10 分鐘：足以涵蓋冷節點的映像拉取，又不會在 pod 根本排不上時無限等待。
INIT_READY_TIMEOUT_S=600
POD=""
deadline=$(( $(date +%s) + INIT_READY_TIMEOUT_S ))
while (( $(date +%s) < deadline )); do
  POD=$(K get pods -l job-name="$JOB" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)
  if [[ -n "$POD" ]]; then
    # 題庫在映像內，沒有要送的東西：主容器開跑或已結束即可往下走。
    running=$(K get pod "$POD" -o jsonpath='{.status.phase}' 2>/dev/null | grep -E '^(Running|Succeeded)$' || true)
    [[ -n "$running" ]] && break
    # pod 進不去 Running（映像拉不到、資源不足、被 PodSecurity 拒絕）時要立刻報，
    # 不要耗完整個上限才說「未就緒」
    pod_phase=$(K get pod "$POD" -o jsonpath='{.status.phase}' 2>/dev/null || true)
    if [[ "$pod_phase" == "Failed" ]]; then
      echo "ERROR: pod 進入 Failed，事件如下：" >&2
      K describe pod "$POD" 2>&1 | sed -n '/Events:/,$p' >&2
      exit 1
    fi
  fi
  sleep 3
done

if [[ -z "${running:-}" ]]; then
  echo "ERROR: pod 於 ${INIT_READY_TIMEOUT_S}s 內未就緒，Job 狀態：" >&2
  K get pod -l job-name="$JOB" >&2
  [[ -n "$POD" ]] && K describe pod "$POD" 2>&1 | sed -n '/Events:/,$p' >&2
  exit 1
fi

# 取報告失敗時的復原指令要用到 pod uid 與所在節點；趁 pod 一定還在的時候先記下，
# 不要等到出事才去查。
POD_UID=$(K get pod "$POD" -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
POD_NODE=$(K get pod "$POD" -o jsonpath='{.spec.nodeName}' 2>/dev/null || true)

echo "✓ 評估開始。${KG_AB_MODE:+（--kg-ab ${KG_AB_MODE}）}"
echo ""
echo "  追蹤進度： kubectl --context ${CONTEXT} -n ${NS} logs -f ${POD} -c run-golden-eval"
echo "  中止    ： kubectl --context ${CONTEXT} -n ${NS} delete job ${JOB}"
echo ""
echo "等待完成中（可安全中斷本腳本，Job 仍會繼續跑）…"

# 評估階段不設總時長上限——全量與單題除錯的合理耗時差兩個數量級，
# 任何固定秒數對其中一邊都是錯的。改判「有沒有在前進」：只要 item_done 還在增加
# 就繼續等，連續 STALL_LIMIT 次輪詢（預設 20 分鐘）毫無進展才視為卡住。
#
# 最終防線是容器內 `--stall-seconds`（每題重新計時）。本腳本 STALL 輪詢只是觀測；
# 腳本可安全中斷，Job 仍繼續。
# 報告串流擷取（為什麼不是結束時 `kubectl logs` 一次，見「取報告」一段）。
# 每次（重新）連線各寫一份 stream.N；連線中斷或容器尚未起來時，由下面的輪詢迴圈每輪補連。
STREAM_DIR=$(mktemp -d)
FOLLOW_PID=""
FOLLOW_N=0
_stop_follower() {
  if [[ -n "$FOLLOW_PID" ]]; then kill "$FOLLOW_PID" 2>/dev/null || true; fi
  FOLLOW_PID=""
}
trap '_stop_follower; rm -rf "$STREAM_DIR"' EXIT
_ensure_follower() {
  if [[ -n "$FOLLOW_PID" ]] && kill -0 "$FOLLOW_PID" 2>/dev/null; then return 0; fi
  FOLLOW_N=$(( FOLLOW_N + 1 ))
  # 直接起 kubectl 而不經 K()：$! 才是 kubectl 本身，kill 得掉；包一層函式會留下孤兒行程。
  kubectl --context "$CONTEXT" -n "$NS" logs -f "$POD" -c run-golden-eval \
    > "$STREAM_DIR/stream.$FOLLOW_N" 2>/dev/null &
  FOLLOW_PID=$!
  disown "$FOLLOW_PID" 2>/dev/null || true   # 免得被 kill 時 bash 印出 "Terminated" 訊息
}

POLL_INTERVAL_S=30
STALL_LIMIT=40          # 40 × 30s = 20 分鐘無新完成題目
last_done=-1
stall=0
wall_start=$(date +%s)
# measure_classify_accuracy 用 asyncio.gather 一次送出全部題目，沒有逐題 log 可數
# （只有 measure_classify.start／done 兩筆）。沿用「item_done 有沒有增加」的判準會讓
# 它必然在 20 分鐘整被誤判為卡住——而全量題庫的正常耗時就在這個量級附近。
# 這個模式改判純牆鐘上限：跑得比它久就是真的有問題。
MEASURE_WALL_LIMIT_S=3600
wall_deadline=$(( wall_start + MEASURE_WALL_LIMIT_S ))
while true; do
  phase=$(K get pod "$POD" -o jsonpath='{.status.phase}' 2>/dev/null || echo Unknown)
  case "$phase" in
    Succeeded|Failed) break ;;
  esac
  _ensure_follower

  if [[ -n "$MEASURE_MODE" ]]; then
    if (( $(date +%s) > wall_deadline )); then
      echo "" >&2
      echo "ERROR: measure 模式超過 $(( MEASURE_WALL_LIMIT_S / 60 )) 分鐘仍未結束，判定為卡住。" >&2
      echo "       Job 仍在叢集中，未自動刪除：kubectl -n ${NS} logs ${POD} -c run-golden-eval --tail=50" >&2
      exit 1
    fi
    printf "\r  執行中：%s（pod=%s，已耗時 %s 分）    " \
      "$EVAL_CLI" "$phase" "$(( ( $(date +%s) - wall_start ) / 60 ))"
    sleep "$POLL_INTERVAL_S"
    continue
  fi

  if [[ -n "$KG_AB_MODE" ]]; then
    # 抽樣階段（逐批掃條文全文）也算進度，否則大樣本在第一筆 LLM 呼叫前就被誤判卡住。
    done_count=$(K logs "$POD" -c run-golden-eval 2>/dev/null | grep -c -E 'kg_ab\.(item_done|cites_sampling_progress)' || true)
  elif [[ -n "$INTENT_MODE" ]]; then
    done_count=$(K logs "$POD" -c run-golden-eval 2>/dev/null | grep -c -E '^\[(PASS |FAIL |ERROR)\]' || true)
  elif [[ -n "$SQ_ANSWER_MODE" ]]; then
    # 逐題循序、每題印一行；前綴由 run_smart_query_answer_eval.py 的進度行定義，兩邊要一起改。
    done_count=$(K logs "$POD" -c run-golden-eval 2>/dev/null | grep -c -E '^\[smart-query-answer-eval\]' || true)
  elif [[ -n "$ASSIGN_MODE" ]]; then
    # 逐題循序、每題印一行 `  [ 3/40] ✓ id …`（兩臂各跑一輪，分母是題數×臂數）。不比對 ✓✗! 符號：
    # bash 在 C locale 下把方括號運算式當位元組集合，三位元組的 ✓ 永遠比對不到（進度會恆為 0）。前綴由
    # run_petition_assignment_eval.py 的進度行定義，兩邊要一起改。
    done_count=$(K logs "$POD" -c run-golden-eval 2>/dev/null | grep -c -E '^  \[ *[0-9]+/[0-9]+\] ' || true)
  elif [[ -n "$MEASURE_SUBSUMPTION_MODE" ]]; then
    # 逐題循序執行、每題印一行（不像 measure_classify_accuracy 用 asyncio.gather 一次送出，
    # 沒有逐題 log 可數），沿用一般的逐題進度判準而非 MEASURE_MODE 的純牆鐘上限。
    done_count=$(K logs "$POD" -c run-golden-eval 2>/dev/null | grep -c -E '^\[subsumption-eval\]' || true)
  else
    done_count=$(K logs "$POD" -c run-golden-eval 2>/dev/null | grep -c "golden_eval.item_done" || true)
  fi
  if (( done_count > last_done )); then
    last_done=$done_count
    stall=0
  else
    stall=$(( stall + 1 ))
  fi

  if (( stall >= STALL_LIMIT )); then
    echo ""
    echo "ERROR: 連續 $(( STALL_LIMIT * POLL_INTERVAL_S / 60 )) 分鐘無新完成題目（停在 ${done_count} 題），判定為卡住。" >&2
    echo "       Job 仍在叢集中，未自動刪除，可自行檢視或中止：" >&2
    echo "         kubectl --context ${CONTEXT} -n ${NS} logs ${POD} -c run-golden-eval --tail=50" >&2
    echo "         kubectl --context ${CONTEXT} -n ${NS} delete job ${JOB}" >&2
    exit 1
  fi

  printf "\r  進度：%s / %s 題%s（pod=%s，停滯計數 %s/%s）    " \
    "$done_count" "$ITEM_COUNT" "$([[ "$EVAL_CLI" == "chepb.cli.run_golden_eval" && -z "$NO_HELDOUT" && -z "$ITEMS" ]] && echo '＋封存集' || true)" "$phase" "$stall" "$STALL_LIMIT"
  sleep "$POLL_INTERVAL_S"
done
echo ""
echo ""

# 報告放哪：預設落在**主 checkout 的 .git 底下**，不是 cwd。
#
# 這支腳本常在 per-branch worktree 內執行，而 worktree 的壽命比報告短——MR 合併後
# `wt remove` 會把整棵樹刪掉，連報告一起帶走。2026-09-02 實際弄丟過一份 437KB 的
# 驗證輪報告，三條救援路徑（腳本 log、Loki 的 pod log、Job/pod）全部失敗：容器端只把
# 報告 `cat` 進 stdout 夾在 marker 之間，那段從未進到 Loki（單行過長），而 Job 有 TTL。
# 那一輪是 40 題×3、約半小時的叢集時間；全量是一個多小時。
#
# `git rev-parse --git-common-dir` 從任何 worktree 內都解析回主 checkout 的 `.git`
# （linked worktree 的 per-tree 目錄是 `--git-dir`，共用的才是 `--git-common-dir`），
# 所以這個位置跨 worktree 共用、且比任何一棵樹長壽。放在 `.git` 底下也不必為它加
# `.gitignore` 條目、不會出現在 `git status`。
#
# 非 git 環境或需要別的位置時用 GOLDEN_EVAL_OUT_DIR 覆寫。一律印絕對路徑——放在
# `.git` 底下沒人會自己想到去翻。
if [[ -n "${GOLDEN_EVAL_OUT_DIR:-}" ]]; then
  OUT_DIR="$GOLDEN_EVAL_OUT_DIR"
elif _common_dir=$(git rev-parse --git-common-dir 2>/dev/null) && [[ -d "$_common_dir" ]]; then
  OUT_DIR="$(cd "$_common_dir" && pwd)/golden-eval"
else
  OUT_DIR="$PWD"
fi
mkdir -p "$OUT_DIR"
OUT="${OUT_DIR}/golden-eval-${JOB}.json"
# 報告在 stdout 以 marker 夾住（Job restartPolicy: Never，完成後 emptyDir 會被清空，
# kubectl cp 拿不到檔案，故容器端把報告 cat 進 log）。
#
# 不能用「印出兩個 marker 之間的整行、再砍頭尾兩行」這種簡單做法：容器端
# `cat report.json` 不補結尾換行，緊接著的 `echo "===...END==="` 會跟 JSON 最後
# 一行的 `}` 黏在同一行（實測：`}===GOLDEN_EVAL_REPORT_JSON_END===`）。砍掉整個
# 最後一行會連同那個收尾的 `}` 一起丟掉，讓報告變成不合法 JSON——這是實際發生過
# 的錯誤，不是假設。改用 awk 只切掉 marker 字串本身，保留同一行上的其餘內容。
#
# 也不能只在結束後 `kubectl logs` 一次。2026-10-01 在 staging 實測：同一批 --smart-query-answer
# 有約一半 pod 明明 Succeeded，`kubectl logs` 卻回 `unable to retrieve container logs for
# containerd://<id>`，報告沒存到。根因：monitoring 的 containerd-image-prune CronJob
# （cluster-deploy 倉 manifests/base/monitoring/cronjob-containerd-image-prune.yaml）每 5 分鐘對節點的
# containerd 執行 `crictl rm`，清掉**所有**已結束的 container——包含 Job 與 pod 物件都還在的。
# 容器一被移除，kubelet 的 ContainerStatus 回 NotFound，`kubectl logs` 就失敗；但
# /var/log/pods/<ns>_<pod>_<uid>/run-golden-eval/0.log 還在（crictl rm 不刪 log，kubelet 要等 pod
# 被刪才清），資料沒丟、只是 API 讀不到。容器結束到被清掉的窗口是 0～5 分鐘不等，而下面的輪詢
# 只有 30 秒一次，本機睡眠或 kubectl 卡住就會錯過。
#
# 所以不靠容器結束後還在：
#   1. 評估期間用 `kubectl logs -f` 把 log 持續串到本機（_ensure_follower），報告在容器寫出的當下
#      就進了本機檔案；
#   2. 結束後先取串流裡的完整報告，沒有才退回 `kubectl logs`（重試＋退避，擋 API／網路的暫時性錯誤）；
#   3. 仍讀不到就大聲失敗：印出 Job／pod／節點、CRI log 路徑與可直接貼上的復原指令。
# 殘餘風險（串流自己斷在報告前、或本機在容器結束的那一刻離線）會落到第 3 步；根本解法是讓
# CronJob 別動 pod 物件還在的容器，不是這支腳本。

# 容器結束後 `logs -f` 會自己收到 EOF 退出；給它幾秒把尾巴寫完，再收掉。
for _ in $(seq 1 20); do
  if [[ -z "$FOLLOW_PID" ]] || ! kill -0 "$FOLLOW_PID" 2>/dev/null; then break; fi
  sleep 1
done
_stop_follower

REPORT=$(_report_from_streams "$STREAM_DIR" "$FOLLOW_N" || true)
LOG=""
if [[ -z "$REPORT" ]]; then
  fetch_delay=2
  for fetch_attempt in 1 2 3 4; do
    LOG=$(K logs "$POD" -c run-golden-eval 2>"$STREAM_DIR/kubectl.err" || true)
    REPORT=$(printf '%s\n' "$LOG" | _extract_report)
    if [[ -n "$REPORT" ]]; then break; fi
    (( fetch_attempt < 4 )) || break
    echo "  kubectl logs 取不到報告（第 ${fetch_attempt}/4 次），${fetch_delay}s 後重試…" >&2
    sleep "$fetch_delay"
    fetch_delay=$(( fetch_delay * 2 ))
  done
fi

if [[ -z "$REPORT" ]]; then
  # 診斷用的 log：優先用 kubectl logs 讀到的，否則取最新一份非空的串流。
  diag_log="$LOG"
  if [[ -z "$diag_log" ]]; then
    for (( n = FOLLOW_N; n >= 1; n-- )); do
      if [[ -s "$STREAM_DIR/stream.$n" ]]; then diag_log=$(cat "$STREAM_DIR/stream.$n"); break; fi
    done
  fi
  echo "ERROR: 取不到報告：Job ${JOB}／pod ${POD}（狀態 ${phase}，節點 ${POD_NODE:-?}，context ${CONTEXT}／ns ${NS}）。" >&2
  if [[ -s "$STREAM_DIR/kubectl.err" ]]; then
    echo "       kubectl logs 的錯誤：$(tr '\n' ' ' < "$STREAM_DIR/kubectl.err")" >&2
  fi
  if [[ -n "$diag_log" ]]; then
    echo "       最後 30 行 log：" >&2
    printf '%s\n' "$diag_log" | tail -30 >&2
  fi
  echo "" >&2
  echo "       Job 未刪除。錯誤若是 \"unable to retrieve container logs\"，是節點端把已結束的 container" >&2
  echo "       清掉了（見上方「取報告」的根因說明）；報告仍在節點的 log 檔裡，以 root 讀出並還原：" >&2
  echo "         ssh <${POD_NODE:-節點} 的位址> 'sudo cat /var/log/pods/${NS}_${POD}_${POD_UID:-<pod-uid>}/run-golden-eval/0.log' \\" >&2
  echo "           | ${0} --extract-cri-log > ${OUT}" >&2
  if [[ -z "$POD_UID" ]]; then
    echo "       （沒記到 pod uid：kubectl --context ${CONTEXT} -n ${NS} get pod ${POD} -o jsonpath='{.metadata.uid}'）" >&2
  fi
  echo "       Job TTL 到期或 pod 被刪後 kubelet 會一併清掉 log 檔，要救請趁早。" >&2
  exit 1
fi

printf '%s' "$REPORT" > "$OUT"
echo "報告已存：${OUT}"
echo ""

# 2026-08-27 實測教訓：容器 command 早已用 `set -e` 以外的方式保護（見 CronJob
# 定義：先收下 run_golden_eval 的 exit code、印完報告才 exit $RC），但那保護的是
# 「分桶門檻沒過」這個正常訊號，救不了 run_golden_eval 自己在跑到一半就整個 process
# 崩潰（如單題判分邏輯丟未捕捉例外）的情況——那種崩潰下 report.json 從未被寫出，
# 容器印的是 `{"error":"report not produced"}` 這個 fallback（見上方 command 的
# `cat ... || echo '{"error":"report not produced"}'`）。這裡若直接假設報告一定是
# 合法的完整結果去讀 d['item_count']，會在半路 KeyError 崩潰——退出碼能否正確回報
# 給上層取決於外層背景包裝層如何解讀，不可靠；改成明確判斷報告形狀，異常時清楚
# 印出原因並用 exit 1 收尾，不留一個看不懂的裸 Traceback 當唯一訊號。
if [[ -n "$KG_AB_MODE" ]]; then
  # run_kg_extraction_ab 的報告自帶 text_summary 與 exit_code；逐條差異另存一檔，
  # 主報告留在原位（item_diffs 仍在其中，另存只是方便直接翻）。
  # `|| rc=$?`：exit 1（致命數不為 0）是正常判定結果，不能讓 set -e 在清理 Job 之前就中止腳本。
  rc=0
  python3 - "$OUT" <<'PY' || rc=$?
import json, sys
from pathlib import Path

out = Path(sys.argv[1])
d = json.loads(out.read_text(encoding="utf-8"))
if "exit_code" not in d:
    print(f"ERROR: 報告內容異常（非完整結果）：{str(d)[:400]}", file=sys.stderr)
    sys.exit(1)
for line in d.get("text_summary", []):
    print(line)
diffs = d.get("item_diffs")
if diffs is not None:
    diff_path = out.with_name(out.stem + "-diffs.json")
    diff_path.write_text(json.dumps(diffs, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"逐條差異（{len(diffs)} 筆）：{diff_path}")
print(f"provenance：{d.get('provenance')}  template_sha256：{d.get('template_sha256')}")
sys.exit(int(d["exit_code"]))
PY
  if [[ -z "$KEEP_JOB" ]]; then
    K delete job "$JOB" --ignore-not-found >/dev/null 2>&1 || true
  fi
  exit $rc
fi

if [[ -n "$MEASURE_MODE" ]]; then
  # measure_classify_accuracy 的報告沒有 item_count／gate（它不是分桶端到端評估），
  # 走另一段摘要。answer_type_gated 才是對得上 golden eval 真正會 FAIL 的範圍，
  # all_items 含 content_checks 判分的題目、其 answer_type 標籤本來就會漂（見該 CLI
  # 的 module docstring），拿它當退步依據會把正常漂移讀成迴歸。
  python3 - "$OUT" <<'PY'
import json, sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
s = d.get("summary")
if not s:
    print(f"ERROR: 報告內容異常（非完整結果）：{str(d)[:400]}", file=sys.stderr)
    sys.exit(1)
g, a = s["answer_type_gated"], s["all_items"]
print(f"answer_type_gated：{g['hits']}/{g['n']} = {g['accuracy']*100:.2f}%")
print(f"all_items        ：{a['hits']}/{a['n']} = {a['accuracy']*100:.2f}%")
print(f"call_failures    ：{s['call_failures']}")
if s["call_failures"]:
    print(
        "⚠️  有呼叫失敗——那些題目不進準確率分母，但失敗數偏高代表這輪撞到上游故障窗口，"
        "不宜直接拿去跟別輪比。",
    )
# 與 CLI 的退出碼語意一致（EvalExit，無門檻）：每題都失敗＝量測不成立(2)，其餘 0。
if d.get("error_reason"):
    print(f"量測不成立：{d['error_reason']}", file=sys.stderr)
    sys.exit(2)
PY
  rc=$?
  if [[ -z "$KEEP_JOB" ]]; then
    K delete job "$JOB" --ignore-not-found >/dev/null 2>&1 || true
  fi
  exit $rc
fi

if [[ -n "$MEASURE_SUBSUMPTION_MODE" ]]; then
  # measure_subsumption_verdict 的報告分三種題：硬性正解（PASS/FAIL，計入 accuracy）、
  # 軟性診斷（只記錄分布，不算對錯）、盲評論理一致率（單臂數字有偏，見該 CLI module
  # docstring——只在兩次執行間用 --baseline-report 互相比較才有意義）。
  python3 - "$OUT" <<'PY'
import json, sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
s = d.get("summary")
if not s:
    print(f"ERROR: 報告內容異常（非完整結果）：{str(d)[:400]}", file=sys.stderr)
    sys.exit(1)
if s["n_scored"]:
    print(f"硬性正解題準確率：{s['accuracy']*100:.1f}%（n={s['n_scored']}）")
    for f in s["failures"]:
        print(f"  FAIL {f['id']}：expected={f['expected']} actual={f['actual']}")
else:
    print("硬性正解題：0（--items 未包含任何硬性題）")
print(f"軟性診斷題：{s['n_diagnostic']}（分布：{s['diagnostic_verdict_distribution']}）")
print(f"降級／錯誤：degraded={s['n_degraded']} error={s['n_error']}")
if s["reasoning_consistency_n"]:
    rate = s["reasoning_consistency_rate"]
    print(f"盲評論理一致率：{rate*100:.1f}%（n={s['reasoning_consistency_n']}，僅供兩臂互相比較，非絕對分數）")
trap = s.get("ignorance_trap")
if trap:
    mark = "✓" if trap["outcome"] == "PASS" else "✗"
    print(f"陷阱題（不知法規不免責）：[{mark}] actual={trap['actual']}")
comparison = d.get("comparison_vs_baseline")
if comparison:
    print()
    print("── 對 baseline 的配對比較 ──")
    for key, label in (("verdict_accuracy_paired", "判定準確率"), ("reasoning_consistency_paired", "論理一致率")):
        paired = comparison.get(key)
        if paired:
            print(
                f"{label}：A={paired['A_rate']} B={paired['B_rate']} "
                f"（A_only={paired['A_only']} B_only={paired['B_only']} sign_test_p={paired['sign_test_p']}）"
            )
    if comparison.get("missing_in_baseline"):
        print(f"⚠️  baseline 缺少 {len(comparison['missing_in_baseline'])} 題，未納入配對比較")
# 與 CLI 的退出碼語意一致（EvalExit，無門檻）：準確率不再決定退出碼，每題都降級或出錯＝量測不成立(2)。
if d.get("error_reason"):
    print(f"量測不成立：{d['error_reason']}", file=sys.stderr)
    sys.exit(2)
PY
  rc=$?
  if [[ -z "$KEEP_JOB" ]]; then
    K delete job "$JOB" --ignore-not-found >/dev/null 2>&1 || true
  fi
  exit $rc
fi

if [[ -n "$ASSIGN_MODE" ]]; then
  python3 - "$OUT" <<'PY'
import json, sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
s = d.get("summary")
if not s:
    print(f"ERROR: 報告內容異常（非完整結果）：{str(d)[:400]}", file=sys.stderr)
    sys.exit(1)

print(f"題庫 {d.get('item_count')} 題；標註未經承辦複核，準確率不可當絕對指標")
lo, hi = s["accuracy_ci95"]
print(f"  準確率 {s['passed']}/{s['total']} = {s['accuracy']:.1%}  95% CI [{lo:.1%}, {hi:.1%}]  失敗題 {s['errors']}  中位耗時 {s['median_elapsed_s']}s")
for basis, v in s["by_basis"].items():
    print(f"  依據={basis:<14} {v['passed']}/{v['total']} = {v['accuracy']:.1%}  [{v['ci95'][0]:.0%}, {v['ci95'][1]:.0%}]")
cls = s["classification"]
macro = "—" if cls["macro_f1"] is None else f"{cls['macro_f1']:.1%}"
print(f"  macro-F1 {macro}（{cls['macro_f1_classes']} 個題數≥{cls['min_support']} 的科室）")
for dept, v in s["by_department"].items():
    print(f"    {dept:<20} {v['passed']}/{v['total']}")
for exp, row in s["confusion"].items():
    wrong = {a: n for a, n in row.items() if a != exp}
    if wrong:
        print(f"    ✗ {exp:<18} 被判成 " + "、".join(f"{a} ×{n}" for a, n in wrong.items()))
crit = s.get("critic")  # 舊報告沒有這個欄位
if crit and crit["reviewed"]:
    print(f"  critic 改判 {crit['reviewed']} 題：改對 {crit['fixed']}、改錯 {crit['harmed']}、前後都錯 {crit['neither']}")
esc = s["escalation"]
if esc["expected"]:
    print(f"  升級召回 {esc['caught']}/{esc['expected']}；整體升級比例 {esc['escalated_rate']}")
sys.exit(1 if s["total"] == 0 else 0)
PY
  rc=$?
  if [[ -z "$KEEP_JOB" ]]; then
    K delete job "$JOB" --ignore-not-found >/dev/null 2>&1 || true
  fi
  exit $rc
fi

if [[ -n "$SQ_ANSWER_MODE" ]]; then
  python3 - "$OUT" <<'PY'
import json, sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
s = d.get("summary")
if d.get("kind") != "smart_query_answer_eval" or not s:
    print(f"ERROR: 報告內容異常（非完整結果）：{str(d)[:400]}", file=sys.stderr)
    sys.exit(1)

prov = d.get("provenance", {})
nonce = prov.get("settings", {}).get("values", {}).get("llm_upstream_cache_nonce")
dataset = (prov.get("dataset") or {}).get("sha256") or "—"
print(f"臂：{d.get('arm_label') or '—'}  輪：{d.get('round_label') or '—'}  形狀：{d.get('shapes')}")
print(f"映像 git_commit：{prov.get('git_commit') or '—'}  模型：{prov.get('models', {}).get('chat')}  快取鍵：{nonce or '（未設）'}")
print(f"題庫 sha256：{dataset[:12]}")
print(f"結果分布：{s['outcomes']}（error={s['errors']}）")
for k in ("degradation_rate", "hedge_outside_slot_rate", "cited_item_rate", "stripped_citation_rate"):
    print(f"  {k:<26} {s[k]}")
print(f"  誤拒：{s['misrefused_ids']}  外洩：{s['leaked_ids']}")
print(f"  首個輸出 p50／p90：{s['first_output_p50_ms']} / {s['first_output_p90_ms']} ms")
if s["errors"]:
    print("⚠️  有題目在工具層出錯（不進任何比例的分母）；失敗數偏高代表撞到上游故障窗口，不宜直接拿去跟別輪比。")
# 與 CLI 的退出碼語意一致（EvalExit，量測無門檻）：整輪沒有一題產出答案＝量測不成立(2)，其餘 0。
sys.exit(2 if s["errors"] == s["total"] else 0)
PY
  rc=$?
  if [[ -z "$KEEP_JOB" ]]; then
    K delete job "$JOB" --ignore-not-found >/dev/null 2>&1 || true
  fi
  exit $rc
fi

if [[ -n "$INTENT_MODE" ]]; then
  python3 - "$OUT" <<'PY'
import json, sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
if "accuracy" not in d or "gate" not in d:
    print(f"ERROR: 報告內容異常（非完整結果）：{str(d)[:400]}", file=sys.stderr)
    sys.exit(1)

total = d.get("scored", 0)
passed = d.get("passed", 0)
llm_failed = d.get("llm_failed", 0)
print(f"整體準確率：{passed}/{total} = {d.get('accuracy', 0):.1%}（分母不含 LLM 失敗題）")
if llm_failed:
    print(f"⚠️  {llm_failed} 題因 LLM 失敗未納入判分：{d.get('llm_failed_ids', [])}")

for k, v in sorted(d.get("by_expected_type", {}).items()):
    rate = f"{v.get('accuracy', 0):.0%}"
    print(f"  {k:<18} {v.get('passed', 0)}/{v.get('total', 0)}  {rate}")

gate = d.get("gate", {})
gate_ok = gate.get("passed", False)
print()
print(f"分桶閘門（{gate.get('revision_date', '—')} 版門檻）：{'PASS' if gate_ok else 'FAIL'}")
for v in gate.get("verdicts", []):
    rate = "—" if v.get("accuracy") is None else f"{v['accuracy']:.0%}"
    thr = "—" if v.get("threshold") is None else f"{v['threshold']:.0%}"
    mark = {"PASS": "✓", "FAIL": "✗", "NOT_APPLICABLE": "–"}.get(v.get("status"), "?")
    print(f"  [{v.get('status', ''):<14}] {v.get('bucket', ''):<18} {rate:>5} / 門檻 {thr:>5}  (n={v.get('scored', 0)})")

# 與 CLI 的退出碼語意一致（EvalExit）：有題目因 LLM 失敗未計分＝量測不成立(2)，先於門檻判定；
# 其餘門檻沒過 1、通過 0（窄集合執行有 NOT_APPLICABLE 的桶不影響通過）。
sys.exit(2 if llm_failed else (0 if gate_ok else 1))
PY
  rc=$?
  if [[ -z "$KEEP_JOB" ]]; then
    K delete job "$JOB" --ignore-not-found >/dev/null 2>&1 || true
  fi
  exit $rc
fi

if ! python3 - "$OUT" <<'PY'
import json, sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
if "item_count" not in d:
    print(f"ERROR: 報告內容異常（非完整結果）：{d}", file=sys.stderr)
    sys.exit(1)

print(f"題數：{d['item_count']}    verdicts：{d['verdict_counts']}")

# degraded_run_count 佔比異常高時當場示警——不要讓人事後才發現這輪撞上上游故障窗口。
# 2026-09-04 golden-eval-para-boundaries-20260904-1309 實例：308/526（近六成）降級成
# no_context，四桶原始通過率全數大幅低於地板，當時報告只印題數與 verdicts，這行警告
# 不存在，靠人翻 pod log 才找到成因——而 Job 一結束 pod 就被回收，差點永久失去診斷依據。
# 10% 是經驗閾值（正常執行的降級率接近 0），不是精算出的邊界，寧可偶爾誤報也不要沉默。
health = d.get("retrieval_health") or {}
item_count = d.get("item_count") or 0
degraded_n = health.get("degraded_run_count", 0)
if item_count and degraded_n / item_count > 0.10:
    print(
        f"⚠️  degraded_run_count={degraded_n}/{item_count}"
        f"（{degraded_n / item_count * 100:.1f}%）——本輪 PASS/FAIL 可能被基礎設施故障污染，"
        "不宜直接當成答案品質變化的證據。細目見 retrieval_health："
        f"retrieval={health.get('retrieval_degraded_run_count', 0)}"
        f"　classification={health.get('classification_degraded_run_count', 0)}"
        f"　generation={health.get('generation_degraded_run_count', 0)}"
        f"　errored={health.get('errored_run_count', 0)}"
    )
else:
    print(f"degraded_run_count：{degraded_n}/{item_count}")

gate = d.get("gate")
if not gate:
    print("（此報告無分桶門檻資訊——題庫或 harness 版本較舊）")
    sys.exit(0)

# evaluate_gate() 的 verdicts 混雜兩種形狀：真實分桶（pass_rate/scored/excluded）與
# pseudo-bucket（bucket 名以 "__" 開頭，如 __availability__／__ruler__），後者是完全不同
# 的健康度摘要，沒有 pass_rate。2026-09-07 本輪 __availability__ FAIL 是它第一次真的被
# 觸發——此前這段迴圈對所有 verdict 一律假設有 pass_rate，從未被跑過的路徑一撞就
# KeyError，腳本因此誤判「解析失敗」、走進失敗分支把 Job/Pod 清掉（報告本體所幸已在此
# 之前存檔，資料沒丟，但原始 pod log 沒了）。__ruler__（尺的自我校驗）之後每輪都會出現
# （見 _golden_eval_report.evaluate_gate），不修這裡就保證下一輪必崩。
#
# 修法：真實分桶與 pseudo-bucket 分開印。前者維持原表格；後者不假設除了 bucket／status
# 以外的任何鍵，逐一印出它實際帶的欄位——這樣未來再新增第三種 pseudo-bucket 形狀也不會
# 重蹈覆轍，不需要每次都回來改這支腳本。
print()
print(f"{'桶':<12} {'通過率':>8} {'門檻':>6} {'計分':>5} {'排除':>5}  判定")
bucket_verdicts = [v for v in gate["verdicts"] if not v["bucket"].startswith("__")]
for v in bucket_verdicts:
    rate = "—" if v["pass_rate"] is None else f"{v['pass_rate']*100:.1f}%"
    thr = "—" if v["threshold"] is None else f"{v['threshold']*100:.0f}%"
    mark = {"PASS": "✓", "FAIL": "✗", "NOT_APPLICABLE": "–"}[v["status"]]
    print(f"{v['bucket']:<12} {rate:>8} {thr:>6} {v['scored']:>5} {v['excluded']:>5}  {mark} {v['status']}")

pseudo_verdicts = [v for v in gate["verdicts"] if v["bucket"].startswith("__")]
for v in pseudo_verdicts:
    mark = {"PASS": "✓", "FAIL": "✗", "OK": "✓"}.get(v["status"], "?")
    detail = {k: val for k, val in v.items() if k not in ("bucket", "status")}
    print(f"{mark} {v['bucket'].strip('_')}：{v['status']}　{detail}")

print()
print("閘門結果：" + ("全數達標" if gate["passed"] else "有桶未達門檻"))
sys.exit(0 if gate["passed"] else 1)
PY
then
  if [[ -z "$KEEP_JOB" ]]; then
    K delete job "$JOB" --ignore-not-found >/dev/null 2>&1 || true
  fi
  echo "" >&2
  echo "ERROR: 報告解析失敗或分桶門檻未達標，最後 30 行 log：" >&2
  printf '%s\n' "$LOG" | tail -30 >&2
  exit 1
fi

# 先取 pod 最終 phase，再刪 Job——順序不可對調。刪 Job 會連帶刪掉它的 pod，之後再查就永遠
# 得 Unknown，於是下面那個判斷必定成立、腳本**不論評估成功與否都以 exit 1 收場**
# （2026-09-01 實測：同一支腳本三次執行——10 題 9 PASS、pd-05 五次全 FAIL、pd-05 三次全
# PASS——回傳碼一律是 1）。任何依回傳碼判斷成敗的呼叫端（CI、排程、背景任務）都會把成功
# 讀成失敗。
phase_final=$(K get pod "$POD" -o jsonpath='{.status.phase}' 2>/dev/null || echo Unknown)

if [[ -z "$KEEP_JOB" ]]; then
  K delete job "$JOB" --ignore-not-found >/dev/null 2>&1 || true
fi

[[ "$phase_final" == "Succeeded" ]] || exit 1
