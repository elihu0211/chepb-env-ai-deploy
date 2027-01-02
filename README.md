# chepb-env-ai-deploy

chepb（環境知識庫／法規諮詢平台）的 Kubernetes 部署清單，以 GitOps 管理：期望狀態寫在 git，由各叢集的 Argo CD 同步。本文給部署與維運人員；coding agent 的規則見 [`AGENTS.md`](AGENTS.md)，操作文件見 [`docs/`](docs/README.md)。

## 系統全貌

```mermaid
---
config:
  look: neo
---
flowchart LR
    code["程式碼庫<br/>KMENV/chepb-env-ai"] -->|"ci、建置、掃描"| ghcr[("ghcr.io 映像")]
    ghcr -->|"偵測新 tag"| iu["Argo CD Image Updater"]
    iu -->|"commit images:"| main["本庫 main"]
    main -->|"同步"| staging["staging 叢集"]
    main -->|"人執行 promote-prod"| tag["tag prod/vX.Y.Z"]
    tag -->|"追最高版本"| prod["prod 叢集"]
    platform["cluster-deploy<br/>平台層"] -.-> staging
    platform -.-> prod
```

## 環境

| 項目 | staging | prod |
|------|---------|------|
| 叢集 | staging-server | TWCC |
| namespace | `chepb-staging`、`langfuse` | `chepb`、`langfuse-prod` |
| Argo CD 同步來源 | `main` | 最高版本的 `prod/vX.Y.Z` tag |
| 新映像上線 | Image Updater 自動 | 人執行 [`promote-prod`](docs/promote-prod.md) |
| 清單改動生效 | 合併即同步 | 下一次晉升 |
| 上線紀錄 | `main` 的 commit | Releases、Deployments `production`、tag 訊息 |
| 容量設定 | [`capacity/staging-server.yaml`](capacity/staging-server.yaml) | [`capacity/twcc-prod.yaml`](capacity/twcc-prod.yaml) |

兩個叢集各跑一套本地 Argo CD，不跨叢集部署。

## 變更如何上線

```mermaid
---
config:
  look: neo
---
flowchart TD
    pr["清單 PR"] --> ci{"ci-ok 通過？"}
    ci -->|"否"| pr
    ci -->|"是"| merge["squash 合併進 main"]
    merge --> stg["staging 同步"]
    img["程式碼庫發布新映像"] --> iu["Image Updater 寫入 main"] --> stg
    stg --> ready{"驗收完成？"}
    ready -->|"是"| promote["人執行 promote-prod"]
    promote --> gate{"晉升門禁通過？"}
    gate -->|"否"| stop["停止，prod 不變"]
    gate -->|"是"| live["建 prod/vX.Y.Z，prod 換版"]
    live --> smoke{"smoke test 退步？"}
    smoke -->|"是"| rollback["自動回退"]
    smoke -->|"否"| done["完成"]
```

| 追溯問題 | 看哪裡 |
|----------|--------|
| staging 跑哪些映像 | `apps/overlays/staging/kustomization.yaml` 的 `images:`；Image Updater 的 commit 訊息 |
| prod 跑哪一版 | 最高版本的 `prod/v*` tag；資源標籤 `app.kubernetes.io/version`（[查法](docs/promote-prod.md#目前上線版本)） |
| 為什麼這樣設計 | [`docs/decisions.md`](docs/decisions.md) |

## 目錄

| 路徑 | 內容 |
|------|------|
| `apps/` | 應用工作負載：`base/<unit>/`、`components/`、`overlays/<env>/` |
| `infrastructure/` | 租戶自管的資料層（PostgreSQL、Valkey、SeaweedFS）、namespace、RBAC、網路 |
| `clusters/` | 各環境的 Argo CD 物件（[說明](clusters/README.md)） |
| `components/` | 跨層共用的 Kustomize Component（對外網域、資料保留期限、git 來源） |
| `capacity/` | 叢集容量設定（[說明](capacity/README.md)） |
| `ci/scripts/`、`ci/security/` | 部署門禁與 trivy 豁免政策；路徑常數在 `ci/scripts/_paths.py` |
| `ci/release/` | prod 晉升與回退腳本 |
| `ci/schemas/` | kubeconform 的本地 schema（[說明](ci/schemas/README.md)） |
| `.github/workflows/` | CI、映像稽核、晉升、回退 |
| `tests/prometheus-rules/` | 告警規則單元測試 |
| `tests/waf/` | 測試區 WAF：稽核日誌不含登入憑證、上傳的本體上限與暫存檔清理（以部署的映像實跑，需要 docker） |
| `scripts/` | 人在本機執行的維運腳本 |
| `docs/` | 操作指南、參考與決策紀錄 |

叢集共用物件（Argo CD、CNI、Gateway、cert-manager、CNPG operator、儲存類別、監控堆疊、平台告警）與節點主機設定屬於平台庫 `cluster-deploy`。

## Kustomize 組成

```mermaid
---
config:
  look: neo
---
flowchart LR
    base["apps/base/&lt;unit&gt;"] --> overlay["apps/overlays/&lt;env&gt;"]
    comp["apps/components"] --> overlay
    shared["components/"] --> overlay
    ibase["infrastructure/base"] --> ioverlay["infrastructure/overlays/&lt;env&gt;"]
    shared --> ioverlay
    overlay --> app1["chepb-apps-&lt;env&gt;"]
    ioverlay --> app2["chepb-infrastructure-&lt;env&gt;"]
```

| 規則 | 說明 |
|------|------|
| base 與環境無關 | namespace、priority class、Secret、對外路由、容量等差異放 overlay，用 patch 表達 |
| 映像 tag 只在 overlay | `overlays/<env>/kustomization.yaml` 的 `images:`；自建映像以內容雜湊命名 |
| 設定單一來源 | ConfigMap 由 `configMapGenerator` 產生；對外網域在 `components/cluster-domain` |

## 自動化

| Workflow | 觸發 | 工作 | 失敗時 |
|----------|------|------|--------|
| [`ci`](.github/workflows/ci.yml) | PR；晉升時呼叫 | 建置全部 build root、部署門禁、kubeconform、kube-linter、promtool、trivy 設定掃描、Renovate 設定驗證、WAF 稽核日誌測試 | `ci-ok` 紅燈 |
| `ci` 的 `automerge` job | PR 帶 `automerge` 標籤 | `ci-ok` 通過後 squash 合併並刪分支 | 不合併 |
| [`audit`](.github/workflows/audit.yml) | 每週、手動 | 重掃已部署的第三方映像與 Keycloak；比對上游專案公告（[D35](docs/decisions.md)） | 可修復的 CRITICAL、可升版修復的上游公告（high／critical）、掃不到或讀不到即紅燈；可修復的 HIGH 只警告 |
| [`promote-prod`](.github/workflows/promote-prod.yml) | 手動 | 晉升、建版本 tag 與 Release、等新版換好後 smoke test | 推送前停止；退步自動回退；等不到新版換好就紅燈 |
| [`rollback-prod`](.github/workflows/rollback-prod.yml) | 手動 | 比對 migration 後回到先前的版本 | 不建 tag |

只需一個 secret `GHCR_TOKEN`；倉庫端設定見 [`docs/github-settings.md`](docs/github-settings.md)。工具映像以 digest 釘在 [`ci/tool-images.env`](ci/tool-images.env)。

### 部署門禁

清單以 [`ci/scripts/run-deploy-gates.sh`](ci/scripts/run-deploy-gates.sh) 為準。

| 類別 | 擋下的問題 |
|------|------------|
| 容量 | ResourceQuota 與節點預算不符、PVC 超過上限、資料庫儲存縮小 |
| 網路 | 工作負載缺連線標籤或出口政策、路由沒有對應的 ingress、路由公開 API 規格、前端 CSP 兩區不一致 |
| Argo CD 與平台 | AppProject 未涵蓋來源或種類、sync hook 風險、Helm chart 渲染失敗 |
| 應用契約 | 清單不滿足所引用映像的要求 |
| 映像與機密 | 釘選的 digest 不存在、沒人使用的 `images:` 項目、SealedSecret 密文格式錯誤 |
| 合併流程 | `automerge` job 合併了沒帶標籤的 PR，或依事件 payload 判斷標籤 |
| 守門自測 | 帶 `--selftest` 的腳本先自我驗證 |

## 與程式碼庫的介面

| 本庫使用者 | 依賴 | 取得方式 |
|------------|------|----------|
| 應用契約守門 | 程式碼庫從程式推導的需求 | overlay 引用的 backend 映像之 OCI label `tw.gov.chepb.deploy-contract`；讀不到即失敗 |
| `scripts/ops/run-golden-eval.sh` | 隨映像出貨的題庫 | 在叢集內以 Job 執行 |
| `scripts/ops/llm-structured-check.sh` | backend 映像內的 LLM client 與 prompt 模組 | 在 staging backend pod 內執行；模組搬移時要同步改 |

## Secrets

```mermaid
---
config:
  look: neo
---
flowchart LR
    edit["kubeseal 直接更新 SealedSecret<br/>（兩區目前停用 reseal-secrets.sh）"] --> sealed["SealedSecret"]
    sealed -->|"PR 合併、Argo CD 同步"| ctrl["sealed-secrets controller"]
    ctrl --> secret["Secret"]
```

明文不進版控，CI 不持有解密金鑰。目前 staging（2026-12-15 起）與 prod（2026-12-16 起）均停用 `reseal-secrets.sh`，詳見 [`docs/reseal-prod-secret.md`](docs/reseal-prod-secret.md)。

## 本機工具

| 工具 | 用途 |
|------|------|
| `kubectl` | 渲染清單、叢集存取 |
| `python3`＋`pyyaml` | 部署門禁 |
| `helm` | 部署門禁的 chart 渲染（需網路） |
| `gh`（含 `read:packages`）或環境變數 `GHCR_TOKEN` | 守門讀取映像 label 與 digest |
| `kubeconform`、`kube-linter`、`trivy`、`promtool` | 重現 CI 檢查 |
| `sops`、`age`、`kubeseal` | 機密管理 |
| `jq` | 手動 Job 與部分維運步驟 |

驗證指令見 [`AGENTS.md`](AGENTS.md#commands)。

## 常用維運

| 任務 | 入口 |
|------|------|
| 晉升前確認 staging 就緒 | `scripts/ops/check-staging-ready.sh` |
| 查告警、失敗 Job、錯誤日誌 | `scripts/ops/chepb-check.sh` |
| 檢查上游 LLM structured output | `scripts/ops/llm-structured-check.sh` |
| 節點擴充後同步容量 | [`capacity/README.md`](capacity/README.md) |
| 手動資料作業 | `scripts/ops/run-*.sh`；規則見 [`docs/one-off-jobs.md`](docs/one-off-jobs.md) |
| Keycloak 管理 client 與首位管理員 | [`scripts/keycloak-bootstrap/`](scripts/keycloak-bootstrap/README.md) |
| 晉升、回退、還原、憑證 | [`docs/README.md`](docs/README.md) |
