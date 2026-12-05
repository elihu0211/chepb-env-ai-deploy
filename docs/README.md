# 文件索引

[← chepb-deploy](../README.md)

| 文件 | 類型 | 適用 |
|------|------|------|
| [argocd-repository.md](argocd-repository.md) | 操作指南 | staging、prod：Argo CD 讀取本庫的 deploy key、staging Image Updater 的 registry 憑證 |
| [github-settings.md](github-settings.md) | 參考 | 倉庫設定：workflow 依賴的 secret（只有 `GHCR_TOKEN`）、ruleset、environment、repo 設定 |
| [promote-prod.md](promote-prod.md) | 操作指南 | prod：晉升（`prod/v*` tag 與版號）、掃描把關在哪裡、回退、dry-run |
| [restore-postgres.md](restore-postgres.md) | 操作指南 | staging、prod：還原 Postgres 備份到暫時 Cluster 並比對資料（Barman Cloud plugin，D28），含時間點還原（prod 已演練）與未演練的範圍 |
| [reseal-prod-secret.md](reseal-prod-secret.md) | 操作指南 | staging、prod：更新應用機密並在本機重新封裝 |
| [one-off-jobs.md](one-off-jobs.md) | 操作指南 | staging、prod：手動建立一次性 Job 與配套 ConfigMap 的生命週期（TTL、`ownerReferences`） |
| [rename-kb-escaped-documents.md](rename-kb-escaped-documents.md) | 操作指南 | staging、prod：手動還原 `kb.documents` 的逸出檔名（`_E4_B8_83`）與重新解析，含前後 SELECT 驗證 |
| [decisions.md](decisions.md) | 說明（決策紀錄） | staging、prod：以 CI 守門取代人工核准、Image Updater 與 prod 的隔離、digest 釘選、目錄依環境命名、prod 追 `prod/v*` tag、prod 的晉升政策、欄位擁有權交給 SSA、parse worker 依通道拆 Deployment 與滾出順序、手動一次性 Job 的生命週期與 `stale-job-reaper` 退役條件、託管遷到 GitHub 與晉升的權限與權杖、CI 收斂到只需要 `GHCR_TOKEN`（不用 GitHub App、機密手動封裝、晉升直接推 `main`）、staging 只上線 `ci` 通過的 `main`（程式碼庫的 `build` 接在 `ci` 之後） |
| [parse-worker-concurrency-staging-measurement.md](parse-worker-concurrency-staging-measurement.md) | 說明（實測報告） | staging 實測；prod：parse-worker 並行上限 3→4 的線上影響與是否合併 |
| [vpa-inplace-staging.md](vpa-inplace-staging.md) | 說明（實測紀錄） | staging：VPA InPlaceOrRecreate 就地調整實測與對 prod 的結論 |
