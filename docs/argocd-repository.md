---
type: how-to
applies-to: staging, prod
---

# Argo CD 倉庫與 registry 憑證

各環境的 Argo CD 從 GitHub 讀取本庫。Secret 不進 git，由人在叢集端建立；私鑰與 token 只留在叢集。切換日的完整順序見 [cutover-github.md](cutover-github.md)；這份是各項憑證怎麼建、輪替與疑難排解。

**`url` 逐字等於該環境的 `clusters/<env>/git-source.yaml` 的 `git-repo-url`**（[staging](../clusters/staging/git-source.yaml)、[prod](../clusters/prod/git-source.yaml)）。兩個環境的形式不同——它們各自的叢集認得什麼就寫什麼——所以下面的指令一律從那個檔案讀值，不要手抄：它是本庫唯一寫出 URL 的地方，Application、ApplicationSet、AppProject 的 `sourceRepos` 全由它灌入（[decisions.md](decisions.md) D17）。

URL 要同時被三處承認，缺一整套 Application 都會壞，而本庫的門禁看不到這三處（D17）：

1. 本環境 `argocd` namespace 的 repository Secret：`url` 逐字相同（Argo CD 以精確字串找憑證，`ssh://git@ssh.github.com:443/…` 與 `git@github.com:…`、`https://github.com/…` 是三個不同的來源）。公開倉庫用 `https://` 時不需要這個 Secret。
2. 平台層 `cluster-deploy` 管的 AppProject `default` 的 `sourceRepos`：`chepb-root` 屬 `default` project。
3. SSH 形式要 `argocd-ssh-known-hosts-cm` 有該 host 的 key：`github.com` 與 `[ssh.github.com]:443` 是 Argo CD 內建的，不必加。

| 環境 | kube context | 讀庫方式 | 另需 |
|------|--------------|----------|------|
| staging | `envcite-staging` | `ssh://git@ssh.github.com:443/…`（測試區出口不放行 22）＋**可寫** deploy key：Image Updater 以同一把 key 寫回 overlay 的 `images:` | registry 憑證 `chepb-registry-ghcr`（Image Updater 查 tag） |
| prod | `twcc-prod` | `https://github.com/…`，公開倉庫免憑證（唯讀：prod 不寫回，追 `prod/v*` tag，見 [promote-prod.md](promote-prod.md)） | 無 |

prod 的另一種做法是 SSH＋**唯讀** deploy key（形式 `git@github.com:…`，步驟同 staging 但不勾 write）。預設採 https：公開倉庫不必管理金鑰、沒有輪替；代價是倉庫哪天轉回私有，prod 會立刻讀不到，要先改成 SSH（走下面「更換 URL 形式」的兩階段）。

## staging

### 登錄 deploy key

1. 在暫存目錄產生金鑰對，**不設 passphrase**（Argo CD 無法輸入）：

   ```bash
   ssh-keygen -t ed25519 -N '' -C 'argocd@chepb-staging' -f ./chepb-deploy-key
   ```

2. GitHub → 本庫 → Settings → Deploy keys → Add deploy key：貼上 `chepb-deploy-key.pub`，**勾選 Allow write access**。
3. 不需要任何 ruleset 繞過設定：`main` 不設「必須經 PR」或「必要檢查」，這把 key 可以直接推（[github-settings.md](github-settings.md)）。它能推 `main` 與 tag，而 prod 只追 `prod/v*` tag、`prod/*` 的建立不限身分（只禁止更新與刪除），所以保護依賴這把 key 只存在 staging 叢集（[decisions.md](decisions.md) D2、D22）。
4. 建立 repository Secret（名稱與舊 host 的 `repo-chepb-deploy` 不同，兩個並存直到切換完成）：

   ```bash
   kubectl --context envcite-staging -n argocd create secret generic repo-chepb-deploy-github \
     --from-literal=type=git \
     --from-literal=url="$(sed -n 's/^  git-repo-url: //p' clusters/staging/git-source.yaml)" \
     --from-file=sshPrivateKey=./chepb-deploy-key
   kubectl --context envcite-staging -n argocd label secret repo-chepb-deploy-github argocd.argoproj.io/secret-type=repository
   ```

5. 驗證 Argo CD 讀得到本庫（`CONNECTION STATUS` 為 `Successful`），通過後刪除本機金鑰檔：

   ```bash
   argocd --kube-context envcite-staging --core repo list
   rm -f ./chepb-deploy-key ./chepb-deploy-key.pub
   ```

### 建立 registry 憑證

Image Updater 查 registry 用的 Secret 在 `argocd` namespace。帳號用有 `ghcr.io/kmenv/chepb-env-ai/*` 讀權的 classic PAT（scope 只勾 `read:packages`）；建議用一個專用帳號建 token，不要用個人主帳號。

```bash
read -rp  'GitHub 使用者名稱: ' GH_USER
read -rsp 'PAT（read:packages）: ' GH_PAT; echo
kubectl --context envcite-staging -n argocd create secret docker-registry chepb-registry-ghcr \
  --docker-server=ghcr.io \
  --docker-username="$GH_USER" --docker-password="$GH_PAT"
unset GH_USER GH_PAT
```

驗證：Image Updater 的 log 沒有 `chepb-staging` 的 registry 認證錯誤。

```bash
kubectl --context envcite-staging -n argocd logs deploy/argocd-image-updater-controller --since=10m | grep chepb-staging
```

### 映像拉取憑證 `chepb-registry-secret`

這是另一件事：kubelet 拉映像用的 Secret，不是 Image Updater 的 `chepb-registry-ghcr`。所有工作負載（Deployment、CronJob、Job，含 `scripts/ops/` 的一次性 Job）的 `imagePullSecrets` 都引用同一個名稱 `chepb-registry-secret`；它是每個環境各一份的 SealedSecret（`apps/overlays/<env>/sealed-secrets/chepb-registry-secret.yaml`，docker-registry 型、伺服器 `ghcr.io`，namespace 分別是 `chepb-staging` 與 `chepb`），加密內容綁名稱與 namespace，兩區要各自封裝，且 staging 與 prod 是兩台獨立的 sealed-secrets controller。封裝與輪替的指令見 [cutover-github.md](cutover-github.md) 階段 C2（staging）與 E1（prod）；切換完成、該文件刪除後，照同樣的 `kubectl create secret docker-registry … --dry-run=client -o yaml | kubeseal …` 做，PAT 同樣只勾 `read:packages`。

## prod

預設的 `https://github.com/…`（公開倉庫）叢集端什麼都不用建。確認 Argo CD 讀得到（`--core` 讀 kube context 的預設 namespace，所以指到 `argocd`）：

```bash
kubectl config view --minify --flatten --context twcc-prod > ./prod-argocd.kubeconfig
kubectl --kubeconfig ./prod-argocd.kubeconfig config set-context --current --namespace argocd
KUBECONFIG=./prod-argocd.kubeconfig argocd --core repo list
rm -f ./prod-argocd.kubeconfig
```

改走 SSH 唯讀 deploy key 時（一次做完，不印出私鑰，本機金鑰隨暫存目錄刪除；需要已登入、對本庫有 admin 權的 gh；`url` 要先把 `clusters/prod/git-source.yaml` 改成 `git@github.com:…` 形式）：

```bash
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
ssh-keygen -q -t ed25519 -N '' -C 'argocd@chepb-prod' -f "$WORK/chepb-deploy-key"
gh repo deploy-key add "$WORK/chepb-deploy-key.pub" --title 'argocd@chepb-prod'   # 預設唯讀
kubectl --context twcc-prod -n argocd create secret generic repo-chepb-deploy-github \
  --from-literal=type=git \
  --from-literal=url="$(sed -n 's/^  git-repo-url: //p' clusters/prod/git-source.yaml)" \
  --from-file=sshPrivateKey="$WORK/chepb-deploy-key" \
  --dry-run=client -o yaml | kubectl --context twcc-prod apply -f -
kubectl --context twcc-prod -n argocd label secret repo-chepb-deploy-github argocd.argoproj.io/secret-type=repository --overwrite
```

## 輪替

先加新、驗證、再移舊，中間不會斷線。

1. 依該環境的步驟產生新金鑰對並登錄（staging 勾 write；prod 若用 SSH 不勾 write）。
2. 以 `--dry-run=client -o yaml | kubectl apply -f -` 改寫 `repo-chepb-deploy-github`，`kubectl label … --overwrite` 補標籤。
3. 驗證 `repo list` 為 `Successful`。
4. 在 GitHub 移除舊公鑰，刪除本機金鑰檔。

registry 憑證：在 GitHub 建立新 PAT，以同樣方式改寫 `chepb-registry-ghcr`（Image Updater），再重新封裝兩區的 `chepb-registry-secret`（kubelet；上面「映像拉取憑證」），驗證 Image Updater 的 log 與 pod 都拉得到映像後撤銷舊 token。

## 更換 URL 形式

換 host、換形式（例如 prod 從 https 改 SSH）或倉庫改名／轉移到組織，都是**兩階段**變更，順序反了整套 Application 都壞（2026-11-10 prod 事故，D17）：

1. 先讓叢集端認得新 URL，**舊的保留**：新增一個 `url` 為新形式的 repository Secret（需要憑證的形式）、平台層在 AppProject `default` 的 `sourceRepos` 加上新 URL。用 `argocd --core repo list` 確認兩個都是 `Successful`。
2. 再改 `clusters/<env>/git-source.yaml` 那一個值，走一般 PR。prod 要等下一次晉升才生效，晉升後確認 `chepb-root`、`chepb-apps-prod`、`chepb-infrastructure-prod`、`langfuse-prod-helm` 都是 Synced／Healthy。
3. 最後才移除舊形式的 Secret 與平台層的舊項目。

## 疑難排解

| 症狀 | 處置 |
|------|------|
| Application `authentication required`、`SSH agent requested but SSH_AUTH_SOCK not-specified` | Secret 的 `url` 與該環境 `git-source.yaml` 的 `git-repo-url` 逐字比對（含 scheme、port、`.git`、`git@` 前綴）；找不到 url 相符的 repository Secret 時 Argo CD 就不帶金鑰 |
| `chepb-root` `InvalidSpecError`（`application repo … is not permitted in project 'default'`） | 平台層 AppProject `default` 的 `sourceRepos` 沒有這個 URL（cluster-deploy） |
| 其他 Application `application repo … is not permitted in project 'chepb'` | 本庫渲染結果的 AppProject `chepb` 與該 Application 的 `repoURL` 不一致；`python3 ci/scripts/check-argocd-source-repos.py` 會指出 |
| SSH `Host key verification failed` | `argocd-ssh-known-hosts-cm` 沒有該 host（`github.com`、`[ssh.github.com]:443` 內建；其他 host 要由平台層放進去） |
| 連不上倉庫 | 公鑰未登錄，或私鑰與公鑰不是同一對：`ssh-keygen -lf` 比對指紋後重新登錄；deploy key 只能登錄在一個倉庫 |
| Image Updater 寫回被拒 | staging 的 key 未勾 write，或 `main` 的 ruleset 沒放行這把 key |
| Image Updater `unauthorized`／`denied` | `chepb-registry-ghcr` 缺或 token 過期、scope 不是 `read:packages`，或該帳號沒有套件的讀權 |
| 輪替後仍用舊 key | Secret 的標籤遺失：重下 `kubectl label … --overwrite` |
