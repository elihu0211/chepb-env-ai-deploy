---
type: how-to
applies-to: staging, prod
---

# Argo CD 倉庫與 registry 憑證

各環境的 Argo CD 以 SSH deploy key 讀取本庫。Secret 不進 git，由人在叢集端建立；私鑰與 token 只留在叢集。

**`url` 逐字等於該環境的 `clusters/<env>/git-source.yaml` 的 `git-repo-url`**（[staging](../clusters/staging/git-source.yaml)、[prod](../clusters/prod/git-source.yaml)）。兩個環境的形式可以不同——它們各自的叢集認得什麼就寫什麼——所以下面的指令一律從那個檔案讀值，不要手抄：它是本庫唯一寫出 URL 的地方，Application、ApplicationSet、AppProject 的 `sourceRepos` 全由它灌入（[decisions.md](decisions.md) D17）。

URL 要同時被三處承認，缺一整套 Application 都會壞，而本庫的門禁看不到這三處（D17）：

1. 本環境 `argocd` namespace 的 repository Secret：`url` 逐字相同（Argo CD 以精確字串找憑證，`git@gitlab.com:…` 與 `ssh://git@altssh.gitlab.com:443/…` 是兩個不同的來源）。
2. 平台層 `cluster-deploy` 管的 AppProject `default` 的 `sourceRepos`：`chepb-root` 屬 `default` project。
3. `argocd-ssh-known-hosts-cm` 有該 host 的 key：`gitlab.com` 是 Argo CD 內建的，`altssh.gitlab.com` 不是，要由平台層放進去。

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
     --from-literal=url="$(sed -n 's/^  git-repo-url: //p' clusters/staging/git-source.yaml)" \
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

一次做完（不印出私鑰，本機金鑰隨暫存目錄刪除）。需要已登入、具 `thuaisse-lab` Maintainer 的 glab；從本庫根執行（`url` 從 `clusters/prod/git-source.yaml` 讀）：

```bash
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
ssh-keygen -q -t ed25519 -N '' -C 'argocd@chepb-prod' -f "$WORK/chepb-deploy-key"
python3 -c 'import json,sys;print(json.dumps({"title":"argocd@chepb-prod","key":open(sys.argv[1]).read().strip(),"can_push":False}))' "$WORK/chepb-deploy-key.pub" \
  | glab api -X POST projects/thuaisse-lab%2Fchepb-deploy/deploy_keys -H 'Content-Type: application/json' --input -
kubectl --context twcc-prod -n argocd create secret generic repo-chepb-deploy \
  --from-literal=type=git \
  --from-literal=url="$(sed -n 's/^  git-repo-url: //p' clusters/prod/git-source.yaml)" \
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

## 更換 URL 形式

換 host 或換形式（例如 prod 改走 altssh）是**兩階段**變更，順序反了整套 Application 都壞（2026-11-10 prod 事故，D17）：

1. 先讓叢集端認得新 URL，**舊的保留**：新增一個 `url` 為新形式的 repository Secret（同一把 deploy key）、平台層在 AppProject `default` 的 `sourceRepos` 與 `argocd-ssh-known-hosts-cm` 加上新 URL／新 host key。用 `argocd --core repo list` 確認兩個都是 `Successful`。
2. 再改 `clusters/<env>/git-source.yaml` 那一個值，走一般 MR。prod 要等下一次晉升才生效，晉升後確認 `chepb-root`、`chepb-apps-prod`、`chepb-infrastructure-prod`、`langfuse-prod-helm` 都是 Synced／Healthy。
3. 最後才移除舊形式的 Secret 與平台層的舊項目。

## 疑難排解

| 症狀 | 處置 |
|------|------|
| Application `authentication required`、`SSH agent requested but SSH_AUTH_SOCK not-specified` | Secret 的 `url` 與該環境 `git-source.yaml` 的 `git-repo-url` 逐字比對（含 scheme、port、`.git`、`git@` 前綴）；找不到 url 相符的 repository Secret 時 Argo CD 就不帶金鑰 |
| `chepb-root` `InvalidSpecError`（`application repo … is not permitted in project 'default'`） | 平台層 AppProject `default` 的 `sourceRepos` 沒有這個 URL（cluster-deploy） |
| 其他 Application `application repo … is not permitted in project 'chepb'` | 本庫渲染結果的 AppProject `chepb` 與該 Application 的 `repoURL` 不一致；`python3 ci/scripts/check-argocd-source-repos.py` 會指出 |
| SSH `Host key verification failed` | `argocd-ssh-known-hosts-cm` 沒有該 host（非 `gitlab.com` 的 host 要由平台層放進去） |
| 連不上倉庫 | 公鑰未登錄，或私鑰與公鑰不是同一對：`ssh-keygen -lf` 比對指紋後重新登錄 |
| Image Updater 寫回被拒 | staging 的 key 未勾 write，或 `main` 保護未放行 |
| Image Updater `unauthorized`／`denied` | `chepb-registry` 缺或 token 過期、scope 不是 `read_registry` |
| 輪替後仍用舊 key | Secret 的標籤遺失：重下 `kubectl label … --overwrite` |
