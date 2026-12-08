# 文件索引

[← chepb-deploy](../README.md)

## 依情境找文件

```mermaid
---
config:
  look: neo
---
flowchart LR
    q{"要做什麼"}
    q -->|"發版或退版"| p["promote-prod"]
    q -->|"資料庫救回"| r["restore-postgres"]
    q -->|"改機密"| s["reseal-prod-secret"]
    q -->|"Argo CD 讀不到庫或映像"| a["argocd-repository"]
    q -->|"設定倉庫"| g["github-settings"]
    q -->|"跑一次性 Job"| j["one-off-jobs"]
    q -->|"理解設計"| d["decisions"]
```

## 全部文件

| 文件 | 類型 | 內容 | 適用 |
|------|------|------|------|
| [promote-prod.md](promote-prod.md) | 操作指南 | 晉升、smoke test、回退、hotfix、dry-run、疑難排解 | prod |
| [restore-postgres.md](restore-postgres.md) | 操作指南 | 還原備份到暫時 Cluster、時間點還原、驗證 | staging、prod |
| [reseal-prod-secret.md](reseal-prod-secret.md) | 操作指南 | 更新應用機密並在本機重新封裝 | staging、prod |
| [argocd-repository.md](argocd-repository.md) | 操作指南 | Argo CD 讀庫憑證、registry 憑證、輪替、換 URL | staging、prod |
| [one-off-jobs.md](one-off-jobs.md) | 操作指南 | 手動 Job 與配套 ConfigMap 的生命週期 | staging、prod |
| [rename-kb-escaped-documents.md](rename-kb-escaped-documents.md) | 操作指南 | 還原知識庫文件的逸出檔名並重新解析 | staging、prod |
| [github-settings.md](github-settings.md) | 參考 | secret、variables、ruleset、environment、倉庫設定 | 本庫 |
| [decisions.md](decisions.md) | 說明（決策紀錄） | 每項設計的脈絡、取捨與被否決方案 | staging、prod |
| [parse-worker-concurrency-staging-measurement.md](parse-worker-concurrency-staging-measurement.md) | 說明（量測紀錄） | parse worker 並行數對線上查詢的影響 | staging |
| [vpa-inplace-staging.md](vpa-inplace-staging.md) | 說明（量測紀錄） | VPA 就地調整的行為與採用條件 | staging |

各目錄的說明：

| 文件 | 內容 |
|------|------|
| [clusters/README.md](../clusters/README.md) | Argo CD 物件與環境 overlay |
| [clusters/base/README.md](../clusters/base/README.md) | AppProject 權限邊界 |
| [capacity/README.md](../capacity/README.md) | 容量設定與配額推導 |
| [ci/schemas/README.md](../ci/schemas/README.md) | kubeconform schema |
| [scripts/keycloak-bootstrap/README.md](../scripts/keycloak-bootstrap/README.md) | Keycloak 管理 client 與首位管理員 |

## 決策主題

決策紀錄只增不改；同一主題以編號較大且狀態有效者為準。

| 主題 | 決策 |
|------|------|
| prod 晉升政策與版本 tag | D1、D3、D5、D6、D9、D22、D24（提議）、D29 |
| smoke test 與自動回退 | D18、D19、D20 |
| 託管、CI 權限與合併 | D21、D22、D23、D30 |
| staging 自動上線的條件 | D2、D25、D26 |
| Argo CD 行為與清單結構 | D4、D7、D10、D13、D17 |
| 應用契約與工作負載 | D8、D11、D12、D14、D15、D16、D27 |
| 備份 | D28、D29 |
