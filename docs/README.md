# 文件索引

[← chepb-env-ai-deploy](../README.md)

## 全部文件

| 文件 | 類型 | 內容 | 適用 |
|------|------|------|------|
| [promote-prod.md](promote-prod.md) | 操作指南 | 晉升、smoke test、回退、hotfix、dry-run、疑難排解 | prod |
| [restore-postgres.md](restore-postgres.md) | 操作指南 | 還原備份到暫時 Cluster、時間點還原、驗證 | staging、prod |
| [reseal-prod-secret.md](reseal-prod-secret.md) | 操作指南 | 更新應用機密並在本機重新封裝 | staging、prod |
| [ocr-gateway-secret.md](ocr-gateway-secret.md) | 操作指南 | 辨字閘道的兩條路徑（網域、VPN）、連線設定與 VPN 機密封裝 | staging、prod |
| [argocd-repository.md](argocd-repository.md) | 操作指南 | Argo CD 讀庫憑證、registry 憑證、輪替、換 URL | staging、prod |
| [one-off-jobs.md](one-off-jobs.md) | 操作指南 | 手動 Job 與配套 ConfigMap 的生命週期 | staging、prod |
| [github-settings.md](github-settings.md) | 參考 | secret、variables、ruleset、environment、倉庫設定 | 本庫 |
| [decisions.md](decisions.md) | 說明（決策紀錄） | 每項設計的脈絡、取捨與被否決方案 | staging、prod |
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
| prod 晉升政策與版本 tag | D1、D3、D5、D6、D9、D22、D24、D29 |
| smoke test、自動回退與資料庫版本 | D18、D19、D20、D40、D41 |
| 託管、CI 權限與合併 | D21、D22、D23、D30 |
| staging 自動上線的條件 | D2、D25、D26 |
| Argo CD 行為與清單結構 | D4、D7、D10、D13、D17、D44 |
| 應用契約與工作負載 | D8、D11、D12、D14、D15、D16、D27、D42、D45、D46、D47、D48 |
| 備份 | D28、D33 |
| 辨字閘道（知識庫、廢清書附件） | D34、D36、D37、D38、D39、D43 |
| 已部署元件的漏洞稽核與例外 | D35 |
| Langfuse 儲存（ClickHouse、Valkey） | D31 |
