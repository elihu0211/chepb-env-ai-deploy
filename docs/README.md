# 文件索引

[← chepb-deploy](../README.md)

| 文件 | 類型 | 適用 |
|------|------|------|
| [argocd-repository.md](argocd-repository.md) | 操作指南 | staging、prod：Argo CD 讀取本庫的 deploy key、staging Image Updater 的 registry 憑證 |
| [release-prod.md](release-prod.md) | 操作指南 | prod：發版（`prod/v*` tag 與版號）、回退、演練 |
| [reseal-prod-secret.md](reseal-prod-secret.md) | 操作指南 | prod：更新應用機密、CI 封裝所需變數 |
| [decisions.md](decisions.md) | 說明（決策紀錄） | staging、prod：以 CI 守門取代人工核准、Image Updater 與 prod 的隔離、digest 釘選、目錄依環境命名、prod 追 `prod/v*` tag、prod 的發版政策 |
