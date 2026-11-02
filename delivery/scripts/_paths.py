"""部署清單驗證腳本共用的路徑——「部署樹在哪裡」只在這裡寫一次。

這些腳本驗的是部署清單，不是應用程式；它們隨 `infra/` 一起走。日後 infra/ 拆成獨立部署倉時，
改這個檔的兩個常數即可，不必逐支改腳本裡寫死的 `infra/k8s/...`。

路徑是相對於倉庫根（執行時的 cwd）：腳本一律從倉庫根執行（CI、lefthook、`git rev-parse
--show-toplevel` 皆然），子程序（kustomize、git）也以倉庫根為 cwd。
"""

from pathlib import Path

# 本檔位於 <倉庫根>/infra/delivery/scripts/；拆倉後改成對應的深度。
REPO_ROOT = Path(__file__).resolve().parents[3]

# Kubernetes 清單樹（相對倉庫根）。
K8S = Path("infra/k8s")
