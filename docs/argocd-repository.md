---
type: how-to
applies-to: staging, prod
---

# Argo CD 倉庫與 registry 憑證

給建立或輪替憑證的叢集管理者。需要目標叢集的 `kubectl`、本庫 admin 權、`argocd` CLI。憑證只存在叢集端，不進 git。

[← 文件索引](README.md)

## 憑證一覽

```mermaid
---
config:
  look: neo
---
flowchart LR
    repo["本庫"] -->|"git 讀取"| argo["Argo CD"]
    iu["Image Updater"] -->|"staging 寫回 images:"| repo
    ghcr[("ghcr.io")] -->|"查 tag"| iu
    ghcr -->|"拉映像"| kubelet["kubelet"]
```

| Secret | namespace | 用途 | 環境 |
|--------|-----------|------|------|
| `repo-chepb-deploy-github` | `argocd` | Argo CD 讀庫、Image Updater 寫回的 deploy key | staging；prod 僅在改用 SSH 時 |
| `chepb-registry-ghcr` | `argocd` | Image Updater 查 tag | staging |
| `chepb-registry-secret` | 應用 namespace | kubelet 拉映像（SealedSecret，進版控） | 兩區 |

| 環境 | context | 讀庫方式 |
|------|---------|----------|
| staging | `envcite-staging` | SSH over 443（出口不放行 22），deploy key **可寫** |
| prod | `twcc-prod` | HTTPS，公開倉庫免憑證；只讀 |

## URL 必須三處一致

各環境的 URL 只寫在 `clusters/<env>/git-source.yaml`（[staging](../clusters/staging/git-source.yaml)、[prod](../clusters/prod/git-source.yaml)），Application、ApplicationSet 與 AppProject `chepb` 由它灌入（[D17](decisions.md)）。以下三處在本庫之外，門禁看不到：

| 位置 | 要求 | 管理者 |
|------|------|--------|
| repository Secret 的 `url` | 與 `git-repo-url` 逐字相同（SSH、HTTPS、不同 host 是不同來源） | 叢集管理者 |
| AppProject `default` 的 `sourceRepos` | 含該 URL（`chepb-root` 屬 `default`） | `cluster-deploy` |
| `argocd-ssh-known-hosts-cm` | SSH 形式需要 host key；`github.com` 與 `[ssh.github.com]:443` 內建 | `cluster-deploy` |

指令一律從檔案讀 URL，不手抄。

## 建立 staging deploy key

1. 產生金鑰（不設 passphrase）：

   ```bash
   ssh-keygen -t ed25519 -N '' -C 'argocd@chepb-staging' -f ./chepb-deploy-key
   ```

2. 本庫 Settings → Deploy keys 加入 `chepb-deploy-key.pub`，勾 **Allow write access**。
3. 建立 repository Secret：

   ```bash
   kubectl --context envcite-staging -n argocd create secret generic repo-chepb-deploy-github \
     --from-literal=type=git \
     --from-literal=url="$(sed -n 's/^  git-repo-url: //p' clusters/staging/git-source.yaml)" \
     --from-file=sshPrivateKey=./chepb-deploy-key
   kubectl --context envcite-staging -n argocd label secret repo-chepb-deploy-github argocd.argoproj.io/secret-type=repository
   ```

4. 確認 `CONNECTION STATUS` 為 `Successful`，刪除本機金鑰：

   ```bash
   argocd --kube-context envcite-staging --core repo list
   rm -f ./chepb-deploy-key ./chepb-deploy-key.pub
   ```

這把 key 能推 `main` 與新的 tag，而推 `prod/v*` 會讓 prod 換版，所以只能存在 staging 叢集（[D22](decisions.md)）。

## 建立 registry 憑證

使用只有 `read:packages` 的 classic PAT，建議用專用帳號。同一把 token 存四處：兩區的 `chepb-registry-secret`（SealedSecret）、本庫的 Actions secret `GHCR_TOKEN`、staging 的 `argocd/chepb-registry-ghcr`。最後這份省不掉：Image Updater 不接受別的 namespace 的 `pullSecret`。

新叢集第一次建立 `chepb-registry-ghcr`：

```bash
read -r 'GH_USER?GitHub 使用者名稱: '
read -rs 'GH_PAT?PAT（read:packages）: '; echo
kubectl --context envcite-staging -n argocd create secret docker-registry chepb-registry-ghcr \
  --docker-server=ghcr.io \
  --docker-username="$GH_USER" --docker-password="$GH_PAT"
unset GH_USER GH_PAT
```

上面的 `read` 語法為 zsh；bash 改用 `read -rp`、`read -rsp`。

在分支上執行，一次更新所有存放處（token 隱藏輸入，不落地）：

```bash
python3 scripts/ops/rotate-registry-token.py
```

預設用 `twcc-prod`、`envcite-staging` 兩個 kube context；沒有 context 時以 `PROD_KUBECTL`、`STAGING_KUBECTL` 指定指令（例如經 SSH 的 `sudo kubectl`），先加 `--check` 確認連得到。之後提交兩個 SealedSecret、開 PR、合併、晉升。驗證查 tag 沒有認證錯誤：

```bash
kubectl --context envcite-staging -n argocd logs deploy/argocd-image-updater-controller --since=10m | grep chepb-staging
```

### 映像拉取憑證

| 性質 | 說明 |
|------|------|
| 名稱 | 所有工作負載的 `imagePullSecrets` 都用 `chepb-registry-secret` |
| 檔案 | `apps/overlays/<env>/sealed-secrets/chepb-registry-secret.yaml` |
| 兩區各自封裝 | 密文綁名稱與 namespace，且兩叢集的 sealed-secrets 金鑰不同 |
| 做法 | `kubectl create secret docker-registry … --dry-run=client -o yaml \| kubeseal …` |

## prod

HTTPS 形式不需建立任何東西。確認讀得到：

```bash
kubectl config view --minify --flatten --context twcc-prod > ./prod-argocd.kubeconfig
kubectl --kubeconfig ./prod-argocd.kubeconfig config set-context --current --namespace argocd
KUBECONFIG=./prod-argocd.kubeconfig argocd --core repo list
rm -f ./prod-argocd.kubeconfig
```

倉庫若改為私有，改用 SSH **唯讀** deploy key，URL 依[更換 URL 形式](#更換-url-形式)切換：

```bash
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
ssh-keygen -q -t ed25519 -N '' -C 'argocd@chepb-prod' -f "$WORK/chepb-deploy-key"
gh repo deploy-key add "$WORK/chepb-deploy-key.pub" --title 'argocd@chepb-prod'
kubectl --context twcc-prod -n argocd create secret generic repo-chepb-deploy-github \
  --from-literal=type=git \
  --from-literal=url="$(sed -n 's/^  git-repo-url: //p' clusters/prod/git-source.yaml)" \
  --from-file=sshPrivateKey="$WORK/chepb-deploy-key" \
  --dry-run=client -o yaml | kubectl --context twcc-prod apply -f -
kubectl --context twcc-prod -n argocd label secret repo-chepb-deploy-github argocd.argoproj.io/secret-type=repository --overwrite
```

## 輪替

先加新、驗證、再移舊。

| 憑證 | 步驟 |
|------|------|
| deploy key | 登錄新公鑰 → 以 `--dry-run=client -o yaml \| kubectl apply -f -` 改寫 Secret 並補標籤 → `repo list` 為 `Successful` → 移除舊公鑰與本機檔 |
| PAT | 建新 token → `scripts/ops/rotate-registry-token.py` → PR 合併並晉升 → 確認查 tag 與拉映像正常 → 撤銷舊 token |

## 更換 URL 形式

換 host、換協定、倉庫改名或移轉時，順序錯誤會讓整組 Application 失效。

```mermaid
---
config:
  look: neo
---
flowchart LR
    a["1. 叢集認得新 URL<br/>舊的保留"] --> b["2. 改 git-source.yaml"] --> c["3. 移除舊 URL"]
```

| 階段 | 動作 | 驗證 |
|------|------|------|
| 1 | 新增 repository Secret；平台庫在 `default` 的 `sourceRepos` 加新 URL | `repo list` 新舊皆 `Successful` |
| 2 | 以 PR 改 `clusters/<env>/git-source.yaml`；prod 需晉升才生效 | 各 Application `Synced`、`Healthy` |
| 3 | 移除舊 Secret 與平台庫舊項目 | 狀態不變 |

## 疑難排解

| 症狀 | 原因 | 處置 |
|------|------|------|
| `authentication required`、`SSH_AUTH_SOCK not-specified` | 沒有 `url` 完全相符的 repository Secret | 逐字比對 scheme、port、`.git`、`git@` |
| `chepb-root` 回報 repo 不被 project `default` 允許 | 平台層 `sourceRepos` 缺 URL | 在 `cluster-deploy` 放行 |
| 其他 Application 回報不被 project `chepb` 允許 | 渲染出的來源不一致 | `python3 ci/scripts/check-argocd-source-repos.py` |
| `Host key verification failed` | known hosts 缺該 host | 由平台層加入 |
| 連不上倉庫 | 公鑰未登錄或金鑰不成對 | `ssh-keygen -lf` 比對指紋 |
| Image Updater 寫回被拒 | key 未勾 write，或 `main` 被 ruleset 限制 | 見 [github-settings.md](github-settings.md) |
| Image Updater `unauthorized`／`denied` | PAT 過期、scope 或套件讀權不足 | 換 token |
| 輪替後仍用舊 key | Secret 標籤遺失 | `kubectl label … --overwrite` |
