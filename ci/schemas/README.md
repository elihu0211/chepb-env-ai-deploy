# Vendored kubeconform schemas

`kubeconform` 驗證 manifest 用的 JSON schema 本地副本，讓驗證不依賴外部 CDN 或匿名限流的來源。

[← chepb-deploy](../../README.md)

| 目錄 | 來源 |
|------|------|
| `core/` | [`yannh/kubernetes-json-schema`](https://github.com/yannh/kubernetes-json-schema) 的 `<版本>-standalone-strict/`，版本與 `ci/scripts/run-kubeconform.sh` 的 `-kubernetes-version` 一致 |
| `crds/` | [`datreeio/CRDs-catalog`](https://github.com/datreeio/CRDs-catalog) 對應 group 的目錄；例外見下表 |
| `crds/argocd-image-updater.argoproj.io/` | staging-server 叢集上安裝的 CRD（catalog 版本比叢集舊，缺 `spec.namespace`），重建方式見下 |
| `crds/argoproj.io/application_v1alpha1.json`、`applicationset_v1alpha1.json` | 叢集上安裝的 Argo CD CRD（catalog 版本缺 `tagPrefix`），重建方式同下，CRD 名稱換成 `applications.argoproj.io`／`applicationsets.argoproj.io`，context 用 `twcc-prod` |

檔名與內容須與上游逐位元相同，以 `git clone --sparse` 直接拷貝，不手寫。

`imageupdater_v1alpha1.json` 由叢集的 CRD 產生（Image Updater 由 cluster-deploy 安裝，升級後重建）：取 `v1alpha1` 的 `openAPIV3Schema`，對有 `properties`、未標 `x-kubernetes-preserve-unknown-fields` 的 object 補 `additionalProperties: false`（與 catalog 的 strict 轉換相同）：

```bash
kubectl --context default get crd imageupdaters.argocd-image-updater.argoproj.io -o json | python3 -c '
import json, sys
def strict(s):
    if isinstance(s, dict):
        if s.get("type") == "object" and "properties" in s and "additionalProperties" not in s and not s.get("x-kubernetes-preserve-unknown-fields"):
            s["additionalProperties"] = False
        for v in s.values(): strict(v)
    elif isinstance(s, list):
        for v in s: strict(v)
    return s
crd = json.load(sys.stdin)
v = next(v for v in crd["spec"]["versions"] if v["name"] == "v1alpha1")
json.dump(strict(v["schema"]["openAPIV3Schema"]), sys.stdout, indent=2, ensure_ascii=False); print()
' > ci/schemas/crds/argocd-image-updater.argoproj.io/imageupdater_v1alpha1.json
```

`applicationset_v1alpha1.json` 以同樣方式從叢集的 CRD 重建後，要刪掉 SCM provider／pull request generator 的舊託管平台子結構（本庫不用；repo 內不留該平台字樣，由 `ci/scripts/check-no-legacy-platform.py` 守門）。刪除後 ApplicationSet 若用到該 generator，kubeconform 會報未知欄位：

```bash
python3 - ci/schemas/crds/argoproj.io/applicationset_v1alpha1.json <<'PY'
import json, sys
def strip(o):
    if isinstance(o, dict):
        o.pop("git" + "lab", None)
        for v in o.values(): strip(v)
    elif isinstance(o, list):
        for v in o: strip(v)
d = json.load(open(sys.argv[1])); strip(d)
open(sys.argv[1], "w").write(json.dumps(d, indent=2, ensure_ascii=False) + "\n")
PY
```

`ci/scripts/run-kubeconform.sh` 的 schema 查找順序是本地優先、CDN 殿後；本地與 CDN 都沒有 schema 的 resource kind 會被略過，不影響 `Invalid:` 計數。

## 新增 resource kind 的 schema

變更引入新的 CRD 或 resource kind，使 `run-kubeconform.sh` 出現新的 `Errors:`（manifest 本身沒錯，只是本地沒有該 schema）時：

```bash
# 核心 Kubernetes 資源：從 yannh 拷貝
git clone --depth 1 --filter=blob:none --sparse \
  https://github.com/yannh/kubernetes-json-schema.git /tmp/kc-schema-src
git -C /tmp/kc-schema-src sparse-checkout set <版本>-standalone-strict
# 檔名：{kind 小寫}-{group 第一段}-{version}.json；core v1 無 group 時省略 group 段，例：configmap-v1.json
cp /tmp/kc-schema-src/<版本>-standalone-strict/<kind>-<group>-<version>.json ci/schemas/core/

# CRD：從 CRDs-catalog 拷貝
git clone --depth 1 --filter=blob:none --sparse \
  https://github.com/datreeio/CRDs-catalog.git /tmp/crds-catalog-src
git -C /tmp/crds-catalog-src sparse-checkout set <full.group.name>
mkdir -p ci/schemas/crds/<full.group.name>
cp /tmp/crds-catalog-src/<full.group.name>/<kind 小寫>_<version>.json ci/schemas/crds/<full.group.name>/
```

不確定確切檔名時，執行 `sh ci/scripts/run-kubeconform.sh rendered/`，`Errors:` 訊息會列出完整的 schema URL（含檔名）。
