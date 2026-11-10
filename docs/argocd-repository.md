---
type: how-to
applies-to: staging, prod
---

# Argo CD 倉庫與 registry 憑證

各環境的 Argo CD 以 SSH deploy key 讀取本庫。Secret 不進 git，由人在叢集端建立；私鑰與 token 只留在叢集。`url` 一律是 [`components/git-source`](../components/git-source/git-source.yaml) 的 `git-repo-url`，**逐字相同**；`gitlab.com` 的 host key 已內建。

| 環境 | kube context | deploy key | 另需 |
|------|--------------|------------|------|
| staging | `default` | 可寫（Image Updater 以同一把 key 寫回 overlay 的 `images:`） | registry 憑證 `chepb-registry`（Image Updater 查 tag） |
| prod | `twcc-prod` | **唯讀**（prod 不寫回，追 `prod/v*` tag，見 [promote-prod.md](promote-prod.md)） | 無 |

## staging

### 登錄 deploy key

1. 在暫存目錄產生金鑰對，**不設 passphrase**（Argo CD 無法輸入）：

   ```bash
   ssh-keygen -t ed25519 -N '' -C 'argocd@chepb-staging' -f ./chepb-deploy-key
   ```

2. GitLab → `thuaisse-lab/chepb-deploy` → Settings → Repository → Deploy keys：貼上 `chepb-deploy-key.pub`，**勾選 Grant write permissions to this key**。
3. 同頁 Protected branches：`main` 的 Allowed to push and merge 加入這把 key，否則 Image Updater 寫回被拒。這把 key 能推 `main`，但 prod 只追 protected tag `prod/*`，碰不到 prod（[decisions.md](decisions.md) D2）。
4. 建立 repository Secret：

   ```bash
   kubectl --context default -n argocd create secret generic repo-chepb-deploy \
     --from-literal=type=git \
     --from-literal=url=ssh://git@altssh.gitlab.com:443/thuaisse-lab/chepb-deploy.git \
     --from-file=sshPrivateKey=./chepb-deploy-key
   kubectl --context default -n argocd label secret repo-chepb-deploy argocd.argoproj.io/secret-type=repository
   ```

5. 驗證 Argo CD 讀得到本庫（`CONNECTION STATUS` 為 `Successful`），通過後刪除本機金鑰檔：

   ```bash
   argocd --kube-context default --core repo list
   rm -f ./chepb-deploy-key ./chepb-deploy-key.pub
   ```

### 建立 registry 憑證

Image Updater 查 registry 用的 Secret 在 `argocd` namespace。帳號用程式碼庫專案的 GitLab deploy token：`thuaisse-lab/chepb-1150011621` → Settings → Repository → Deploy tokens，scope 只勾 `read_registry`。

```bash
read -rp  'deploy token 使用者名稱: ' DT_USER
read -rsp 'deploy token: ' DT_PASS; echo
kubectl --context default -n argocd create secret docker-registry chepb-registry \
  --docker-server=registry.gitlab.com \
  --docker-username="$DT_USER" --docker-password="$DT_PASS"
unset DT_USER DT_PASS
```

驗證：Image Updater 的 log 沒有 `chepb-staging` 的 registry 認證錯誤。

```bash
kubectl --context default -n argocd logs deploy/argocd-image-updater-controller --since=10m | grep chepb-staging
```

## prod

一次做完（不印出私鑰，本機金鑰隨暫存目錄刪除）。需要已登入、具 `thuaisse-lab` Maintainer 的 glab：

```bash
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
ssh-keygen -q -t ed25519 -N '' -C 'argocd@chepb-prod' -f "$WORK/chepb-deploy-key"
python3 -c 'import json,sys;print(json.dumps({"title":"argocd@chepb-prod","key":open(sys.argv[1]).read().strip(),"can_push":False}))' "$WORK/chepb-deploy-key.pub" \
  | glab api -X POST projects/thuaisse-lab%2Fchepb-deploy/deploy_keys -H 'Content-Type: application/json' --input -
kubectl --context twcc-prod -n argocd create secret generic repo-chepb-deploy \
  --from-literal=type=git \
  --from-literal=url=ssh://git@altssh.gitlab.com:443/thuaisse-lab/chepb-deploy.git \
  --from-file=sshPrivateKey="$WORK/chepb-deploy-key" \
  --dry-run=client -o yaml | kubectl --context twcc-prod apply -f -
kubectl --context twcc-prod -n argocd label secret repo-chepb-deploy argocd.argoproj.io/secret-type=repository --overwrite
```

驗證（`--core` 讀 kube context 的預設 namespace，所以指到 `argocd`）：

```bash
kubectl config view --minify --flatten --context twcc-prod > ./prod-argocd.kubeconfig
kubectl --kubeconfig ./prod-argocd.kubeconfig config set-context --current --namespace argocd
KUBECONFIG=./prod-argocd.kubeconfig argocd --core repo list
rm -f ./prod-argocd.kubeconfig
```

## 輪替

先加新、驗證、再移舊，中間不會斷線。

1. 依該環境的步驟產生新金鑰對並登錄（staging 勾 write 與 `main` 保護放行；prod 不勾 write）。
2. 以 `--dry-run=client -o yaml | kubectl apply -f -` 改寫 `repo-chepb-deploy`，`kubectl label … --overwrite` 補標籤。
3. 驗證 `repo list` 為 `Successful`。
4. GitLab 移除舊公鑰，刪除本機金鑰檔。

staging 的 deploy token：在程式碼庫建立新 token，以同樣方式改寫 `chepb-registry`，驗證 log 後在 GitLab 撤銷舊 token。

## 疑難排解

| 症狀 | 處置 |
|------|------|
| Application `authentication required` | Secret 的 `url` 與 `git-repo-url` 逐字比對（含 `.git`、`git@` 前綴） |
| 連不上倉庫 | 公鑰未登錄，或私鑰與公鑰不是同一對：`ssh-keygen -lf` 比對指紋後重新登錄 |
| Image Updater 寫回被拒 | staging 的 key 未勾 write，或 `main` 保護未放行 |
| Image Updater `unauthorized`／`denied` | `chepb-registry` 缺或 token 過期、scope 不是 `read_registry` |
| 輪替後仍用舊 key | Secret 的標籤遺失：重下 `kubectl label … --overwrite` |
