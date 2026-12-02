---
type: how-to
applies-to: staging, prod
---

# 切換到 GitHub：Argo CD 讀庫與映像 registry

一次性的切換手冊：staging 先、prod 後；每個階段都能停下來，並附回退。切換前兩區的 Argo CD 仍讀舊倉庫，GitHub 這份的改動不影響線上，直到階段 B（staging）與階段 D（prod）。完成後這份文件可以刪除。

「舊倉庫」指切換前 Argo CD 讀的倉庫，本機以 remote `legacy` 指它。指令從本庫根執行（`origin` 是 GitHub）；叢集操作都由人執行，context：staging `envcite-staging`、prod `twcc-prod`。

**拆成兩次**：階段 B／D 只改「Argo CD 從哪個倉庫讀」（`clusters/<env>/git-source.yaml`），階段 C／E 才改「映像從哪個 registry 拉」。分開的原因：讀庫切換不需要 ghcr.io 上已有映像，不會被應用倉的建置進度擋住；出問題時一次只有一個變數，回退也只退一個。對應兩支 PR：分支 `cutover/github-repo`（讀庫）與 `cutover/github-registry`（映像），都先 draft、切換日才合併。

## 合併順序

1. PR `migrate/github-ci` → `migrate/github-release` → 「移除舊託管平台的設定與字樣」（第三支，標題見 PR 列表；依序；前一支合併、分支刪除後，下一支的目標分支會自動改成 `main`）。這三支不改清單的行為，可以先合併。
2. 階段 B：`cutover/github-repo`。
3. 階段 C：`cutover/github-registry`（含你在 PR 分支上補的重釘 digest 與重新封裝）。

## 前置項目

| # | 項目 | 狀態 | 何時需要 |
|---|------|------|----------|
| 1 | staging 的 Argo CD repository Secret `repo-chepb-deploy-github`（`ssh://git@ssh.github.com:443/…`，可寫 deploy key 已登錄本庫） | 已完成 | 階段 B |
| 2 | `elihu0211/cluster-deploy` 的 AppProject `default` 放行 staging 的新網址（PR #1 已合併、staging 已同步） | 已完成 | 階段 B |
| 3 | 倉庫設定：允許 auto-merge、合併後刪分支、environment `production`（審核者＝擁有者、只允許 `main`）、ruleset `prod-tags-immutable`、secret `SEALED_SECRETS_CERT_PROD` | 已完成 | — |
| 4 | CI App `chepb-ci`＋secrets `CI_APP_ID`、`CI_APP_PRIVATE_KEY` | **待使用者** | 合併 `migrate/github-release` 之前（沒有它，`reseal-secrets` 與 `promote-prod` 跑不起來） |
| 5 | secret `SOPS_AGE_KEY` | **待使用者** | 合併 `migrate/github-release` 之前 |
| 6 | secret `GHCR_TOKEN`（classic PAT，只勾 `read:packages`） | **待使用者** | 階段 C（`ci` 的契約與 digest 守門、`audit`、晉升都要讀 ghcr.io） |
| 7 | secret `APP_REPO_TOKEN`（fine-grained PAT：資源擁有者 KMENV、只選 `chepb-env-ai`、Contents 唯讀） | **待使用者** | 階段 E（第一次在 GitHub 晉升，讀掃描豁免檔） |
| 8 | ruleset `main`（必要檢查 `ci-ok`、不勾「分支需為最新」、繞過：Image Updater 的 deploy key＋CI App）、ruleset `prod/*` 限制建立（只允許 CI App）、environment `production-dry-run` | **待使用者**（依 #4） | 階段 C 之前 |
| 9 | **prod 讀的 cluster-deploy（舊倉庫那一份）的 AppProject `default` 放行 prod 的新網址** | **待使用者** | 階段 D 之前，見 [A2](#a2-prod-讀的-cluster-deploy-先放行新網址) |
| 10 | ghcr.io 上有清單引用的映像（應用倉的建置） | 應用倉 | 階段 C 之前，見 [C1](#c1-前置檢查) |

逐項設定的做法與權限見 [github-settings.md](github-settings.md)。確認「已完成」項目：

```bash
# 3：倉庫設定
gh api repos/{owner}/{repo} --jq '{allow_auto_merge, delete_branch_on_merge}'
gh api repos/{owner}/{repo}/environments --jq '.environments[] | {name, rules: [.protection_rules[].type]}'
gh api repos/{owner}/{repo}/rulesets --jq '.[] | {name, target, enforcement}'
gh secret list

# 1：staging 的 Secret 與 clusters/staging/git-source.yaml 逐字相同，且 Argo CD 連得上
test "$(kubectl --context envcite-staging -n argocd get secret repo-chepb-deploy-github -o jsonpath='{.data.url}' | base64 -d)" \
  = "$(sed -n 's/^  git-repo-url: //p' clusters/staging/git-source.yaml)" && echo "url 相同"
argocd --kube-context envcite-staging --core repo list

# 2：AppProject default 有新網址
kubectl --context envcite-staging -n argocd get appproject default -o jsonpath='{.spec.sourceRepos}'; echo
```

本機取得舊倉庫的位置（主目錄裡非 `origin` 的那個 remote）：

```bash
LEGACY_URL=$(git remote -v | awk '$1 != "origin" && $3 == "(fetch)" {print $2; exit}')   # 在主目錄執行；worktree 共用 remote
git remote add legacy "$LEGACY_URL" 2>/dev/null || git remote set-url legacy "$LEGACY_URL"
git fetch legacy main 'refs/tags/prod/v*:refs/tags/prod/v*'
```

## 階段 A：準備（不影響線上）

### A1 建立 CI App 與 secrets

CI App 的權限見 [github-settings.md](github-settings.md)（Contents、Pull requests 寫入；Checks、Commit statuses 唯讀）：GitHub → Settings → Developer settings → GitHub Apps → New，名稱 `chepb-ci`、關掉 webhook、只能安裝在自己的帳號；安裝時只選本庫；產生 private key。然後（值從檔案讀，不貼進指令）：

```bash
gh secret set CI_APP_ID --body "<App 設定頁的 Client ID>"
gh secret set CI_APP_PRIVATE_KEY < ./chepb-ci.private-key.pem
gh secret set SOPS_AGE_KEY < ~/.config/sops/age/chepb-secrets.txt
gh secret set GHCR_TOKEN        # 互動輸入 PAT
gh secret set APP_REPO_TOKEN    # 互動輸入 PAT
rm -f ./chepb-ci.private-key.pem
```

再依 [github-settings.md](github-settings.md) 補 `main` ruleset、`prod/*` 的建立限制（繞過清單只放 CI App）與 `production-dry-run`。這時 `promote-prod` 與 `rollback-prod` 都能先做 dry-run（要先合併 `migrate/github-release`，workflow 檔要在 `main` 上才能手動執行）：

```bash
gh workflow run rollback-prod.yml --ref main -f dry_run=true     # 只算會建什麼 tag，不建
```

### A2 prod 讀的 cluster-deploy 先放行新網址

prod 的 `chepb-root` 屬 AppProject `default`，它的 `sourceRepos` 由平台層 cluster-deploy 管；prod 目前讀的是舊倉庫那一份（staging 讀的 `elihu0211/cluster-deploy` 已完成，prod 還沒搬）。新網址不先放行，階段 D 的 `chepb-root` 會被拒絕同步（[argocd-repository.md](argocd-repository.md) 疑難排解）。

1. 在 prod 讀的那份 cluster-deploy（舊倉庫）照 `elihu0211/cluster-deploy` 的 PR #1 做同一個改動：`manifests/base/argocd/self/appproject-default.yaml` 的 `sourceRepos` 加一行 `https://github.com/elihu0211/chepb-env-ai-deploy.git`（舊的保留）。開 PR、合併。
2. prod 的 `argocd-self` 沒開 selfHeal（[decisions.md](decisions.md) D17），要手動同步並驗證：

   ```bash
   argocd --kube-context twcc-prod --core app sync argocd-self
   kubectl --context twcc-prod -n argocd get appproject default -o jsonpath='{.spec.sourceRepos}'; echo
   ```

   輸出要含 `https://github.com/elihu0211/chepb-env-ai-deploy.git`，也還含舊網址。
3. 確認 prod 的 repo-server 連得到 GitHub（出口網路可能限制）：

   ```bash
   kubectl --context twcc-prod -n argocd exec deploy/argocd-repo-server -- \
     git ls-remote https://github.com/elihu0211/chepb-env-ai-deploy.git HEAD
   ```

之後 prod 的 cluster-deploy 若也搬到 GitHub，那一次搬遷要保留這一項。

## 階段 B：staging 改讀 GitHub

staging 追 `main`。做法：先讓 GitHub 的 `main` 內容追上舊倉庫並帶有新網址，再在舊倉庫 `main` 推一個**只改 `clusters/staging/git-source.yaml` 的切換 commit**——Argo CD 讀到它，把 `chepb-root` 與兩個 ApplicationSet 的來源換成 GitHub，之後就從 GitHub 讀。

### B1 凍結舊倉庫

```bash
# 通知：切換期間不在舊倉庫晉升、不合併舊倉庫的 MR。然後暫停 Image Updater（它會往舊倉庫 main 寫 commit）：
kubectl --context envcite-staging -n argocd scale deploy/argocd-image-updater-controller --replicas=0
git fetch legacy main
FREEZE=$(git rev-parse legacy/main); echo "$FREEZE"        # 等幾分鐘再取一次，確認不再前進
```

### B2 最後一次同步（舊倉庫 → GitHub）

GitHub 的 `main` 是匯入當時的舊 `main` 再加上遷移 PR；匯入之後舊倉庫新增的 commit（Image Updater、晉升、機密封裝、人的 MR）要帶過來：

```bash
git fetch origin
git switch -c cutover/final-sync origin/main
git merge --no-edit legacy/main      # 兩邊以匯入點為共同祖先做三方合併；衝突以 GitHub 這份為準（git checkout --ours <檔案>）
git push -u origin cutover/final-sync
gh pr create --base main --title "chore: 切換前最後一次同步舊倉庫的 main" --body "切換手冊階段 B2。凍結點 ${FREEZE}。"
```

`ci-ok` 綠燈後合併（squash 即可：內容同步，舊歷史匯入時已在）。再把匯入之後新增的 `prod/*` tag 推上 GitHub（`prod/*` 的建立限 CI App：先把自己暫時加進該 ruleset 的繞過清單，推完移除）：

```bash
git push origin 'refs/tags/prod/*:refs/tags/prod/*'
diff <(git ls-remote --tags legacy 'refs/tags/prod/v*' | awk '{print $2}') \
     <(git ls-remote --tags origin 'refs/tags/prod/v*' | awk '{print $2}') && echo "prod tag 一致"
```

驗證 GitHub 的清單已追上（預期沒有輸出；有差異是 GitHub 這邊多合併了清單變更，確認是你要的）：

```bash
git fetch origin main
git diff --stat legacy/main origin/main -- apps infrastructure clusters components capacity
```

### B3 合併讀庫切換 PR

把 `cutover/github-repo` 轉成 ready，`ci-ok` 綠燈後合併。它改兩個環境的 `git-source.yaml`（staging：`ssh://git@ssh.github.com:443/…`；prod：`https://github.com/…`）。prod 追 tag，所以這支合併不影響 prod；staging 還讀舊倉庫，也不受影響，要等 B4。

### B4 推切換 commit 到舊倉庫

```bash
git fetch legacy main && test "$(git rev-parse legacy/main)" = "$FREEZE" && echo "舊倉庫 main 沒有動"
git fetch origin main
git switch -c cutover/staging-switch legacy/main
git show origin/main:clusters/staging/git-source.yaml > clusters/staging/git-source.yaml
git diff --stat                      # 只應該有 clusters/staging/git-source.yaml
git commit -am "chore(clusters): staging 改由 GitHub 讀本庫（切換 commit）"
git push legacy cutover/staging-switch:main
```

### B5 驗證

等 Argo CD 輪詢（或 `argocd --kube-context envcite-staging --core app get chepb-root --hard-refresh`）：

```bash
want=$(git show origin/main:clusters/staging/git-source.yaml | sed -n 's/^  git-repo-url: //p')
kubectl --context envcite-staging -n argocd get application chepb-root chepb-apps-staging chepb-infrastructure-staging \
  -o custom-columns=NAME:.metadata.name,REPO:.spec.source.repoURL,SYNC:.status.sync.status,HEALTH:.status.health.status
kubectl --context envcite-staging -n argocd get application langfuse-helm -o jsonpath='{.spec.sources[0].repoURL}'; echo
echo "預期 REPO：$want"
scripts/ops/check-staging-ready.sh context envcite-staging
```

預期：四個 Application 的來源都是 `$want`，Synced／Healthy，`check-staging-ready.sh` 全部 ✓。

### B6 恢復 Image Updater

```bash
kubectl --context envcite-staging -n argocd scale deploy/argocd-image-updater-controller --replicas=1
kubectl --context envcite-staging -n argocd logs deploy/argocd-image-updater-controller --since=5m | tail -20
```

寫回的設定不用改：`clusters/staging/image-updater.yaml` 沒指定倉庫，沿用 Application 的來源（現在是 GitHub）與 `repo-chepb-deploy-github` 的可寫 deploy key。實際寫回要等階段 C 之後第一個新映像（舊 registry 不會再有新 tag），在階段 C 驗證。要先確認這把 key 真的能寫：

```bash
# 預期不報錯（唯讀 key 會在這一步被拒）；金鑰檔是建立 deploy key 時留下的，若已刪除就略過這步
GIT_SSH_COMMAND='ssh -i ./chepb-deploy-key -o IdentitiesOnly=yes -p 443' \
  git push --dry-run ssh://git@ssh.github.com:443/elihu0211/chepb-env-ai-deploy.git HEAD:refs/heads/main
```

### 階段 B 回退

- **B4 之前**：什麼都沒改變。`scale … --replicas=1`、刪掉 `cutover/*` 分支即可。
- **B4 之後、Argo CD 還讀得到舊倉庫**（切換 commit 還沒被同步，或同步後來源仍可讀）：在舊倉庫 `main` 推 revert：`git revert --no-edit HEAD` 於 `cutover/staging-switch`、`git push legacy cutover/staging-switch:main`。
- **`chepb-root` 已改指 GitHub 但讀不到**（卡住，舊倉庫的 revert 看不到）：先把來源手動改回舊值，再推 revert：

  ```bash
  OLD=$(git show legacy/main~1:clusters/staging/git-source.yaml | sed -n 's/^  git-repo-url: //p')   # 切換 commit 之前的值
  kubectl --context envcite-staging -n argocd patch application chepb-root --type merge \
    -p "{\"spec\":{\"source\":{\"repoURL\":\"$OLD\"}}}"
  ```

  舊的 repository Secret `repo-chepb-deploy` 與舊倉庫的 deploy key 在階段 F 之前都還在，所以舊來源讀得到。

## 階段 C：staging 的映像改到 ghcr.io

PR `cutover/github-registry`：所有映像路徑 `…/chepb-1150011621/<name>` → `ghcr.io/kmenv/chepb-env-ai/<name>`（tag 格式不變）、Image Updater 的映像來源與憑證、`renovate.jsonc` 的自建映像排除、拿掉 `ci.yml` 的 `SKIP_REGISTRY_GATES` 與 `run-deploy-gates.sh` 的略過機制（三項讀映像的守門恢復執行）、`audit` 加每週排程、刪掉不再使用的 Argo CD 憑證 SealedSecret（`clusters/*/` 的舊 repo 憑證）。**這支 PR 的 `ci` 在你完成 C2 之前是紅燈**（契約與 digest 守門讀 ghcr.io，`kc`、`ci-tool` 的 digest 與加密的 pull secret 都要換成 ghcr.io 的實際值）；綠燈就代表 ghcr.io 準備好了。

### C1 前置檢查

```bash
echo "$GHCR_PAT" | crane auth login ghcr.io -u "$GH_USER" --password-stdin    # 有 read:packages 的 PAT
git switch cutover/github-registry
# 清單引用的每一張映像（tag 與 digest）都要在 ghcr.io：staging 是 tag、kc 帶 digest
python3 - <<'PY' | xargs -n1 crane digest
import yaml
for env in ("staging",):
    for i in yaml.safe_load(open(f"apps/overlays/{env}/kustomization.yaml"))["images"]:
        print(i["newName"] + ":" + i["newTag"] + ("@" + i["digest"] if i.get("digest") else ""))
PY
grep -n 'ghcr.io/kmenv/chepb-env-ai/ci-tool' apps/base/stale-job-reaper/cronjob.yaml
```

缺的 tag：改 PR 分支的 staging overlay 成 ghcr.io 上最新的 tag（Image Updater 之後會接手）。`kc` 與 `ci-tool` 是帶 digest 的：ghcr.io 上重建的映像 digest 與舊 registry 不同，用 `crane digest ghcr.io/kmenv/chepb-env-ai/kc:<tag>` 取得實際值，更新 `apps/base/kustomization.yaml`、兩個 overlay 的 `kc`（`digest:` 或 `newTag: <tag>@<digest>`）與 `apps/base/stale-job-reaper/cronjob.yaml` 的 `ci-tool` 行。Image Updater 的 registry 憑證（[argocd-repository.md](argocd-repository.md)「建立 registry 憑證」）：

```bash
read -rp  'GitHub 使用者名稱: ' GH_USER
read -rsp 'PAT（read:packages）: ' GH_PAT; echo
kubectl --context envcite-staging -n argocd create secret docker-registry chepb-registry-ghcr \
  --docker-server=ghcr.io --docker-username="$GH_USER" --docker-password="$GH_PAT"
```

### C2 在 PR 分支補人工部分

1. **重新封裝兩區的拉取憑證**（`imagePullSecrets` 用的 `chepb-registry-secret`；SealedSecret 綁名稱與 namespace，要各自封裝）。沿用上面的 `GH_USER`、`GH_PAT`：

   ```bash
   kubectl create secret docker-registry chepb-registry-secret --docker-server=ghcr.io \
     --docker-username="$GH_USER" --docker-password="$GH_PAT" --namespace chepb-staging --dry-run=client -o yaml \
     | kubeseal --format yaml --namespace chepb-staging \
         --cert https://chepb-sealed-secrets-staging.envkm.thu.edu.tw/v1/cert.pem \
     > apps/overlays/staging/sealed-secrets/chepb-registry-secret.yaml
   kubeseal --fetch-cert --context twcc-prod --controller-namespace sealed-secrets > /tmp/sealed-secrets-prod.pem
   kubectl create secret docker-registry chepb-registry-secret --docker-server=ghcr.io \
     --docker-username="$GH_USER" --docker-password="$GH_PAT" --namespace chepb --dry-run=client -o yaml \
     | kubeseal --format yaml --namespace chepb --cert /tmp/sealed-secrets-prod.pem \
     > apps/overlays/prod/sealed-secrets/chepb-registry-secret.yaml
   rm -f /tmp/sealed-secrets-prod.pem; unset GH_PAT
   ```

   檔頭的說明註解被 kubeseal 的輸出蓋掉了，補回一行：`# ghcr.io 的唯讀憑證（read:packages）；輪替見 docs/argocd-repository.md。`
2. **把 `main` 上 prod overlay 的 `images:` 改成 ghcr.io 的 digest**：prod 實際跑的是 tag，`main` 上的 prod overlay 只是下一次晉升的暫存，但 `ci` 的 digest 守門會驗它，所以要改成 ghcr.io 上存在的（與晉升同一支腳本）：

   ```bash
   GHCR_TOKEN=$(gh auth token) python3 ci/release/promote-images.py apps/overlays/staging/kustomization.yaml apps/overlays/prod/kustomization.yaml
   ```

3. 推上 PR 分支，等 `ci-ok` 綠燈：

   ```bash
   git commit -am "chore: ghcr.io 的 digest 與拉取憑證" && git push
   ```

### C3 合併與驗證

PR 轉 ready、合併。Argo CD 把 staging 換成 ghcr.io 的映像、新的 `chepb-registry-secret` 與 Image Updater 設定（SealedSecret 與 Deployment 在同一輪同步，pod 可能短暫 `ImagePullBackOff` 後自行恢復）：

```bash
kubectl --context envcite-staging -n chepb-staging get pods
kubectl --context envcite-staging -n chepb-staging get pods -o jsonpath='{range .items[*]}{.spec.containers[*].image}{"\n"}{end}' | sort -u | grep -c ghcr.io
scripts/ops/check-staging-ready.sh context envcite-staging
kubectl --context envcite-staging -n argocd logs deploy/argocd-image-updater-controller --since=10m | grep -i -E 'chepb-staging|error' | tail
```

**寫回驗證**：等應用倉下一次 `main` 建置推出新 tag，Image Updater 會往 GitHub `main` 推 `build: automatic update of chepb-apps-staging`，並觸發 `ci`：

```bash
gh api 'repos/{owner}/{repo}/commits?per_page=3' --jq '.[] | [.sha[0:7], .commit.author.name, .commit.message | split("\n")[0]] | @tsv'
gh run list --branch main --limit 3
```

此後 `audit` 每週跑（排程在這支 PR）；用 `gh workflow run audit.yml` 先手動跑一次確認沒有掃不起來的映像。

### 階段 C 回退

staging 現在讀 GitHub，所以在 GitHub 開 revert PR 還原 `cutover/github-registry`（映像回到舊 registry，舊的 `chepb-registry-secret` 內容一併回來；舊 registry 與舊 deploy token 在階段 F 之前保留）。

## 階段 D：prod 改讀 GitHub

prod 追最高版本的 `prod/v*` tag。做法：以目前上線的 tag 的內容為底，只改 `clusters/prod/git-source.yaml`（與版本標籤），建一個新的版號（晉升版號規則，minor 加一），**這個 tag 要同時存在於 GitHub 與舊倉庫**：舊倉庫的 tag 讓 prod 現在的 Argo CD 看到並改指 GitHub，GitHub 的 tag 讓它之後讀得到（之後的晉升與回退以 GitHub 的 tag 清單為準）。

前提：階段 C 完成且 staging 穩定、[A2](#a2-prod-讀的-cluster-deploy-先放行新網址) 完成、[B2](#b2-最後一次同步舊倉庫--github) 的 `prod/*` tag 兩邊一致、切換期間舊倉庫不再晉升。

### D1 建切換 tag

```bash
git fetch legacy 'refs/tags/prod/v*:refs/tags/prod/v*'
diff <(git ls-remote --tags legacy 'refs/tags/prod/v*' | awk '{print $2}') \
     <(git ls-remote --tags origin 'refs/tags/prod/v*' | awk '{print $2}') && echo "prod tag 兩邊一致"

read -r LIVE LIVE_COMMIT < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 ci/release/prod_tags.py current)
NEXT=$(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 ci/release/prod_tags.py next)
echo "目前上線 ${LIVE}（${LIVE_COMMIT}）→ 切換 tag ${NEXT}"

git switch --detach "$LIVE_COMMIT"
git switch -c cutover/prod-switch
git show origin/main:clusters/prod/git-source.yaml > clusters/prod/git-source.yaml
(cd apps/overlays/prod/version && kustomize edit add label --without-selector --force "app.kubernetes.io/version:${NEXT#prod/}")
git diff --stat                      # 只應該有 clusters/prod/git-source.yaml 與 apps/overlays/prod/version/kustomization.yaml
kubectl kustomize clusters/prod > /dev/null && kubectl kustomize apps/overlays/prod > /dev/null && echo "可建置"
python3 ci/scripts/check-argocd-source-repos.py .
git commit -am "chore(clusters): prod 改由 GitHub 讀本庫（切換 tag ${NEXT}）"
git tag -a "$NEXT" -m "prod ${NEXT#prod/}（切換：prod 改由 GitHub 讀本庫，內容與 ${LIVE} 相同）"
```

只有這兩個檔變，所以這次切換不帶入 `main` 上其他尚未晉升的清單改動——那些仍等下一次晉升（階段 E）。

### D2 推 tag（GitHub 先、舊倉庫後）

順序不能反：舊倉庫一有 tag，prod 的 Argo CD 就會改指 GitHub，GitHub 必須已經有這個 tag。`prod/*` 的建立限 CI App，先把自己暫時加進該 ruleset 的繞過清單，推完移除。

```bash
git push origin "refs/tags/${NEXT}"
git push legacy "refs/tags/${NEXT}"
```

### D3 驗證

等 Argo CD 輪詢（或 `argocd --kube-context twcc-prod --core app get chepb-root --hard-refresh`）：

```bash
kubectl --context twcc-prod -n argocd get application chepb-root chepb-apps-prod chepb-infrastructure-prod \
  -o custom-columns=NAME:.metadata.name,REPO:.spec.source.repoURL,REV:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
kubectl --context twcc-prod -n argocd get application langfuse-prod-helm -o jsonpath='{.spec.sources[0].repoURL}{"  "}{.status.sync.status}{"  "}{.status.health.status}{"\n"}'
echo "預期 REPO：https://github.com/elihu0211/chepb-env-ai-deploy.git；REV：$(git rev-parse "${NEXT}^{commit}")"
kubectl --context twcc-prod -n chepb get deploy -L app.kubernetes.io/version
```

預期：四個 Application 的來源是 GitHub、REV 是切換 tag 的 commit、Synced／Healthy；資源標籤的版本是 `${NEXT#prod/}`。

### 階段 D 回退

不要回退到切換 tag 之前的 tag 而不處理來源——舊倉庫留著時才安全。在兩邊都建一個更高的 patch tag，指回切換前的 commit（roll-forward，不動既有 tag）：

```bash
ROLLBACK_TAG=$(printf 'prod/v%s' "$(echo "${NEXT#prod/v}" | awk -F. '{print $1"."$2"."$3+1}')")
git tag -a "$ROLLBACK_TAG" "$LIVE_COMMIT" -m "回退 ${NEXT}：回到 ${LIVE} 的內容（舊來源）"
git push legacy "refs/tags/${ROLLBACK_TAG}"
git push origin "refs/tags/${ROLLBACK_TAG}"
```

若 `chepb-root` 已改指 GitHub 且讀不到（卡住，看不到舊倉庫的新 tag），先手動改回舊來源，Argo CD 才會去讀舊倉庫的回退 tag：

```bash
OLD=$(git show "${LIVE_COMMIT}:clusters/prod/git-source.yaml" | sed -n 's/^  git-repo-url: //p')
kubectl --context twcc-prod -n argocd patch application chepb-root --type merge -p "{\"spec\":{\"source\":{\"repoURL\":\"$OLD\"}}}"
```

切換 tag 之後，`rollback-prod` 的預設目標與自動回退都不能退到切換 tag 之前的版本（那些 tag 的來源是舊倉庫，舊倉庫關閉後就讀不到）：階段 F 之後，要退版時用 `to` 指定切換 tag 或更新的 tag。

## 階段 E：prod 的映像改到 ghcr.io（第一次在 GitHub 晉升）

`main` 的清單已經引用 ghcr.io（階段 C），prod 在下一次晉升時一次換過去：晉升把 staging 的 ghcr.io tag 解析成 digest 寫進 prod、帶上階段 C 重新封裝的 prod `chepb-registry-secret`。先 dry-run，再正式：

```bash
gh workflow run promote-prod.yml --ref main -f dry_run=true
gh run watch "$(gh run list --workflow promote-prod.yml --limit 1 --json databaseId --jq '.[0].databaseId')" --exit-status
gh workflow run promote-prod.yml --ref main            # 正式；environment 的審核者核准後開始
```

dry-run 綠燈、正式晉升後依 [promote-prod.md](promote-prod.md)「晉升」第 3 步驗證，並確認 prod 的 pod 全部拉到 ghcr.io 的映像：

```bash
kubectl --context twcc-prod -n chepb get pods -o jsonpath='{range .items[*]}{.spec.containers[*].image}{"\n"}{end}' | sort -u
```

回退：`rollback-prod`（回到上一次晉升＝階段 D 的切換 tag 內容，來源是 GitHub；映像仍在舊 registry 時才讀得到，所以階段 F 之前保留舊 registry）。

## 階段 F：收尾

階段 E 穩定一段時間後：

1. 叢集端移除舊憑證：

   ```bash
   kubectl --context envcite-staging -n argocd delete secret repo-chepb-deploy chepb-registry
   kubectl --context twcc-prod -n argocd delete secret repo-chepb-deploy
   # 兩區都只剩 GitHub 的 repository Secret（階段 C 的 PR 把舊 repo 憑證的 SealedSecret 從清單拿掉，Argo CD 已 prune）
   kubectl --context envcite-staging -n argocd get secret -l argocd.argoproj.io/secret-type=repository
   kubectl --context twcc-prod -n argocd get secret -l argocd.argoproj.io/secret-type=repository
   ```

2. 舊倉庫：把它設成唯讀／封存、撤銷上面的 deploy key 與 token；本機 `git remote remove legacy`。
3. 刪掉 `cutover/*` 分支；`ci/scripts/check-no-legacy-platform.py` 的 `PENDING_CUTOVER` 此時應為空（階段 C 的 PR 清掉）。
4. 本文件與 `docs/README.md` 的對應列可以刪除。

## 倉庫轉移到組織（KMENV）之後

倉庫網址會變，`git-source.yaml` 要走 [argocd-repository.md](argocd-repository.md)「更換 URL 形式」的兩階段（GitHub 會重新導向舊網址，但 Argo CD 的憑證與 `sourceRepos` 是逐字比對，不能靠它）。同時：

- ruleset、environment、secrets、CI App、Renovate App 在組織下重建或重新安裝（[github-settings.md](github-settings.md)）。
- `GHCR_TOKEN` 可刪：在各套件 Settings → Manage Actions access 授權本庫讀取，workflow 會退回用 `GITHUB_TOKEN`。
- 設 repo variable `PROMOTERS`（擁有者變成組織後，`github.actor == github.repository_owner` 不再成立）。
