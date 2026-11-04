---
type: how-to
applies-to: staging
---

# Argo CD 倉庫與 registry 憑證

staging-server 的 Argo CD 以 SSH deploy key 讀取本庫，Image Updater 以同一把 key 寫回 overlay 的 `images:`（[`image-updater.yaml`](../clusters/staging-server/image-updater.yaml) 的 git write-back），並用程式碼庫的 deploy token 查 registry 的 tag。兩個 Secret 都不進 git，由人在叢集端建立；私鑰與 token 只留在叢集。

在能以 kube context `default` 操作 staging-server 的機器上執行。

## 登錄 deploy key

1. 在暫存目錄產生金鑰對，**不設 passphrase**（Argo CD 無法輸入）：

   ```bash
   ssh-keygen -t ed25519 -N '' -C 'argocd@chepb-staging' -f ./chepb-deploy-key
   ```

2. GitLab → `thuaisse-lab/chepb-deploy` → Settings → Repository → Deploy keys：貼上 `chepb-deploy-key.pub`，**勾選 Grant write permissions to this key**。
3. 同頁 Protected branches：`main` 的 Allowed to push and merge 加入這把 key，否則 Image Updater 寫回被拒。
4. 建立 repository Secret。`url` 須與 [`components/git-source`](../components/git-source/git-source.yaml) 的 `git-repo-url` **逐字相同**；`gitlab.com` 的 host key 已內建：

   ```bash
   kubectl --context default -n argocd create secret generic repo-chepb-deploy \
     --from-literal=type=git \
     --from-literal=url=git@gitlab.com:thuaisse-lab/chepb-deploy.git \
     --from-file=sshPrivateKey=./chepb-deploy-key
   kubectl --context default -n argocd label secret repo-chepb-deploy argocd.argoproj.io/secret-type=repository
   ```

5. 驗證 Argo CD 讀得到本庫（`CONNECTION STATUS` 為 `Successful`），通過後刪除本機金鑰檔：

   ```bash
   argocd --kube-context default --core repo list
   rm -f ./chepb-deploy-key ./chepb-deploy-key.pub
   ```

## 建立 registry 憑證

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

## 輪替

先加新、驗證、再移舊，中間不會斷線。

deploy key：

1. 產生新金鑰對：`ssh-keygen -t ed25519 -N '' -C 'argocd@chepb-staging' -f ./chepb-deploy-key-new`
2. GitLab 登錄 `chepb-deploy-key-new.pub`，勾 write，`main` 保護放行（同「登錄 deploy key」第 2、3 步）。
3. 更新 Secret：

   ```bash
   kubectl --context default -n argocd create secret generic repo-chepb-deploy \
     --from-literal=type=git \
     --from-literal=url=git@gitlab.com:thuaisse-lab/chepb-deploy.git \
     --from-file=sshPrivateKey=./chepb-deploy-key-new \
     --dry-run=client -o yaml | kubectl --context default apply -f -
   kubectl --context default -n argocd label secret repo-chepb-deploy argocd.argoproj.io/secret-type=repository --overwrite
   ```

4. 依「登錄 deploy key」第 5 步驗證。
5. GitLab 移除舊公鑰，刪除本機金鑰檔：`rm -f ./chepb-deploy-key-new ./chepb-deploy-key-new.pub`

deploy token：在程式碼庫建立新 token，以 `--dry-run=client -o yaml | kubectl apply -f -` 改寫上面的 `chepb-registry`，驗證 log 後在 GitLab 撤銷舊 token。

## 疑難排解

| 症狀 | 處置 |
|------|------|
| Application `authentication required` | Secret 的 `url` 與 `git-repo-url` 逐字比對（含 `.git`、`git@` 前綴） |
| 連不上倉庫 | 公鑰未登錄，或私鑰與公鑰不是同一對：`ssh-keygen -lf` 比對指紋後重做「登錄 deploy key」 |
| Image Updater 寫回被拒 | deploy key 未勾 write，或 `main` 保護未放行：「登錄 deploy key」第 2、3 步 |
| Image Updater `unauthorized`／`denied` | `chepb-registry` 缺或 token 過期、scope 不是 `read_registry`：「建立 registry 憑證」 |
| 輪替後仍用舊 key | Secret 的標籤遺失：重下 `kubectl label … --overwrite` |
