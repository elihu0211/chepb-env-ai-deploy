# Vendored kubeconform schemas

`kubeconform` 驗證 manifest 用的 JSON schema 本地副本，讓驗證不依賴外部 CDN 或匿名限流的來源。

[← infra](../../README.md)

| 目錄 | 來源 |
|------|------|
| `core/` | [`yannh/kubernetes-json-schema`](https://github.com/yannh/kubernetes-json-schema) 的 `<版本>-standalone-strict/`，版本與 `infra/delivery/scripts/run-kubeconform.sh` 的 `-kubernetes-version` 一致 |
| `crds/` | [`datreeio/CRDs-catalog`](https://github.com/datreeio/CRDs-catalog) 對應 group 的目錄 |

檔名與內容須與上游逐位元相同，以 `git clone --sparse` 直接拷貝，不手寫。

`infra/delivery/scripts/run-kubeconform.sh` 的 schema 查找順序是本地優先、CDN 殿後；本地與 CDN 都沒有 schema 的 resource kind 會被略過，不影響 `Invalid:` 計數。

## 新增 resource kind 的 schema

變更引入新的 CRD 或 resource kind，使 `run-kubeconform.sh` 出現新的 `Errors:`（manifest 本身沒錯，只是本地沒有該 schema）時：

```bash
# 核心 Kubernetes 資源：從 yannh 拷貝
git clone --depth 1 --filter=blob:none --sparse \
  https://github.com/yannh/kubernetes-json-schema.git /tmp/kc-schema-src
git -C /tmp/kc-schema-src sparse-checkout set <版本>-standalone-strict
# 檔名：{kind 小寫}-{group 第一段}-{version}.json；core v1 無 group 時省略 group 段，例：configmap-v1.json
cp /tmp/kc-schema-src/<版本>-standalone-strict/<kind>-<group>-<version>.json infra/k8s/schemas/core/

# CRD：從 CRDs-catalog 拷貝
git clone --depth 1 --filter=blob:none --sparse \
  https://github.com/datreeio/CRDs-catalog.git /tmp/crds-catalog-src
git -C /tmp/crds-catalog-src sparse-checkout set <full.group.name>
mkdir -p infra/k8s/schemas/crds/<full.group.name>
cp /tmp/crds-catalog-src/<full.group.name>/<kind 小寫>_<version>.json infra/k8s/schemas/crds/<full.group.name>/
```

不確定確切檔名時，執行 `sh infra/delivery/scripts/run-kubeconform.sh rendered/`，`Errors:` 訊息會列出完整的 schema URL（含檔名）。
