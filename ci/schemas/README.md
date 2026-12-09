# kubeconform 本地 schema

給遇到 schema 錯誤或升級 CRD 的人。本地副本讓驗證不依賴外部 CDN 與匿名限流。

[← chepb-env-ai-deploy](../../README.md)

## 查找順序

```mermaid
---
config:
  look: neo
---
flowchart LR
    r["資源"] --> core["core/"] --> crds["crds/"] --> cdn["上游 CDN"] --> skip["都沒有：略過"]
```

順序與參數以 [`run-kubeconform.sh`](../scripts/run-kubeconform.sh) 為準。

## 來源

| 目錄 | 來源 |
|------|------|
| `core/` | [`yannh/kubernetes-json-schema`](https://github.com/yannh/kubernetes-json-schema) 的 `<版本>-standalone-strict/`，版本同 `-kubernetes-version` |
| `crds/` | [`datreeio/CRDs-catalog`](https://github.com/datreeio/CRDs-catalog) |
| `crds/argocd-image-updater.argoproj.io/` | 叢集安裝的 CRD（catalog 版本落後） |
| `crds/argoproj.io/` 的 `application`、`applicationset` | 叢集安裝的 CRD（catalog 缺 `tagPrefix`） |

取自上游的檔案逐位元相同，不手寫。

## 新增 schema

`run-kubeconform.sh` 的 `Errors:` 會列出缺少的 schema URL 與檔名。

核心資源：

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/yannh/kubernetes-json-schema.git /tmp/kc-schema-src
git -C /tmp/kc-schema-src sparse-checkout set <版本>-standalone-strict
cp /tmp/kc-schema-src/<版本>-standalone-strict/<kind>-<group>-<version>.json ci/schemas/core/
```

CRD：

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/datreeio/CRDs-catalog.git /tmp/crds-catalog-src
git -C /tmp/crds-catalog-src sparse-checkout set <full.group.name>
mkdir -p ci/schemas/crds/<full.group.name>
cp /tmp/crds-catalog-src/<full.group.name>/<kind>_<version>.json ci/schemas/crds/<full.group.name>/
```

## 由叢集 CRD 重建

operator 升版後重建。轉換與 catalog 的 strict 模式相同：有 `properties` 的 object 補 `additionalProperties: false`。Argo CD 的兩個 CRD 改 `kubectl get crd` 的名稱與輸出路徑即可（`applications.argoproj.io`、`applicationsets.argoproj.io`，context `twcc-prod`）。

```bash
kubectl --context envcite-staging get crd imageupdaters.argocd-image-updater.argoproj.io -o json | python3 -c '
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

`applicationset` 重建後，要移除本庫不用的舊託管平台子結構（`check-no-legacy-platform.py` 禁止該字樣）；之後若用到該 generator，kubeconform 會報未知欄位：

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
