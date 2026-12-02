---
type: how-to
applies-to: staging, prod
---

# 切換到 GitHub：Argo CD 讀庫與映像 registry

一次性的切換手冊：staging 先、prod 後；每個階段都能停下來，並附回退。切換前兩區的 Argo CD 仍讀舊倉庫，GitHub 這份的改動不影響線上，直到階段 B（staging）與階段 D（prod）。完成後這份文件可以刪除。

「舊倉庫」指切換前 Argo CD 讀的倉庫，本機以 remote `legacy` 指它。指令從本庫根執行（`origin` 是 GitHub）；叢集操作都由人執行，context：staging `envcite-staging`、prod `twcc-prod`。

**拆成兩次**：階段 B／D 只改「Argo CD 從哪個倉庫讀」（`clusters/<env>/git-source.yaml`），階段 C／E 才改「映像從哪個 registry 拉」。分開的原因：讀庫切換不需要 ghcr.io 上已有映像，不會被應用倉的建置進度擋住；出問題時一次只有一個變數，回退也只退一個。對應兩支 PR：分支 `cutover/github-repo`（讀庫）與 `cutover/github-registry`（映像，只動 staging），都先 draft、切換日才合併；prod 的映像在階段 E 另開 PR（E1）再晉升。

## 合併順序

1. 遷移 PR（#7，已合併：CI、晉升與移除舊託管平台字樣）與 `chore/minimal-ci`（#10：CI 收斂到只需要 `GHCR_TOKEN`）。這兩支不改清單的行為，先合併；`chore/minimal-ci` 合併後，把 `main` 合進 `cutover/github-repo` 與 `cutover/github-registry`（兩分支已先合入它的內容，合併應無衝突）。
2. 階段 B：`cutover/github-repo`。
3. 階段 C：`cutover/github-registry`（只動 staging；含你在 PR 分支上補的 staging 拉取憑證重新封裝）。
4. 階段 E1：從最新的 `main` 開新分支，清掉 prod 與 base 的舊 registry 引用（見階段 E）。

## 前置項目

| # | 項目 | 狀態 | 何時需要 |
|---|------|------|----------|
| 1 | staging 的 Argo CD repository Secret `repo-chepb-deploy-github`（`ssh://git@ssh.github.com:443/…`，可寫 deploy key 已登錄本庫） | 已完成 | 階段 B |
| 2 | `elihu0211/cluster-deploy` 的 AppProject `default` 放行 staging 的新網址（PR #1 已合併、staging 已同步） | 已完成 | 階段 B |
| 3 | 倉庫設定：允許 auto-merge（Renovate 用）、合併後刪分支、environment `production`（審核者＝擁有者、只允許 `main`）、ruleset `prod-tags-immutable`（只禁止更新與刪除，不限制建立）。secret `SEALED_SECRETS_CERT_PROD` 已不用（機密改在本機封裝），可刪 | 已完成 | — |
| 4 | secret `GHCR_TOKEN`（classic PAT，只勾 `read:packages`）：CI **唯一**需要的 secret，不需要 GitHub App | 已設（階段 C 的 PR 上，三項讀映像守門已用它通過） | 階段 C（`ci` 的契約與 digest 守門、`audit`、晉升都要讀 ghcr.io） |
| 5 | environment `production-dry-run`（不設審核、只允許 `main`）；選配 ruleset `main` 只禁止刪除與 force push（**不要**設必要檢查或必須經 PR） | **待使用者** | 階段 C 之前（要做 promote／rollback 的 dry-run 時） |
| 6 | **prod 讀的 cluster-deploy（舊倉庫那一份）的 AppProject `default` 放行 prod 的新網址** | **待使用者** | 階段 D 之前，見 [A2](#a2-prod-讀的-cluster-deploy-先放行新網址) |
| 7 | ghcr.io 上有 staging 清單引用的映像（應用倉的建置） | 應用倉 `main` 的 `build`（run `46887533232`）已推送七顆，tag 見階段 C 的表；backend、`kc`、`ci-tool` 已由階段 C PR 的 `ci` 驗過，其餘用 C1 確認 | 階段 C 之前，見 [C1](#c1-前置檢查) |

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

### A1 設定 GHCR_TOKEN 與 environment

CI 只需要一個 secret：`GHCR_TOKEN`（classic PAT，只勾 `read:packages`），不需要 GitHub App 與其他 secret（[decisions.md](decisions.md) D22；`promote-prod`、`rollback-prod` 用內建 `GITHUB_TOKEN`，機密封裝改在本機）。值互動輸入，不貼進指令；先前為 CI 封裝建立的 `SEALED_SECRETS_CERT_PROD` 已不用，順手刪掉：

```bash
gh secret set GHCR_TOKEN                    # 互動輸入 PAT
gh secret delete SEALED_SECRETS_CERT_PROD   # 已不用
gh secret list                              # 預期只剩 GHCR_TOKEN
```

再依 [github-settings.md](github-settings.md) 建 environment `production-dry-run`。`prod/*` 的 ruleset 只禁止更新與刪除；`main` 不設「必須經 PR」或「必要檢查」（`promote-prod` 與 Image Updater 都直接推 `main`）。這時 `rollback-prod` 就能先做 dry-run（workflow 檔要在 `main` 上才能手動執行）；`promote-prod` 的 dry-run 要等階段 C 之後（解析 digest 與驗證都要讀 ghcr.io 的映像；階段 E1 之前 dry-run 只警告「映像切換未完成」，正式晉升會被擋下）：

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

`ci-ok` 綠燈後合併（squash 即可：內容同步，舊歷史匯入時已在）。再把匯入之後新增的 `prod/*` tag 推上 GitHub（`prod/*` 的 ruleset 只禁止更新與刪除，建立不限，直接推）：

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

PR `cutover/github-registry`（#9）**只動 staging**。prod 的映像、base 的 `kc` 與 `ci-tool` 路徑、prod 的拉取憑證都留在舊 registry，到階段 E 才換：prod 追 tag，`main` 上的改動要等下一次晉升才進 prod，而晉升會把 staging 的映像釘進 prod，所以 prod 的映像與拉取憑證必須在同一次晉升換過去，不能在這一步先動。這支 PR 改：

- `apps/overlays/staging` 的 `images:`：路徑改成 `ghcr.io/kmenv/chepb-env-ai/<name>`，tag 換成 GHCR 上實際存在的版本（下表；舊 registry 的 tag 在 GHCR 上不存在）。`kc`、`ci-tool` 的 `name:` 仍是 base 目前的舊路徑，用 `newName` 換成 ghcr.io，階段 E1 一起清。
- Image Updater（`clusters/staging/image-updater.yaml`）：映像來源改 ghcr.io，憑證改 `argocd/chepb-registry-ghcr`。
- 讀映像的守門（應用契約、連線標籤、釘 digest 存在性）只驗 ghcr.io 的引用；prod 還在舊 registry 的引用印 warning 並略過，不整體關閉（`ci/scripts/_cutover.py`）。這個略過在階段 E1 清空 `PENDING_CUTOVER` 時自動失效（之後有專案映像不在 ghcr.io 就紅燈）；在那之前，`promote-prod` 的正式晉升會被擋下，dry-run 只警告。
- 拿掉 `ci.yml` 的 `SKIP_REGISTRY_GATES`、`renovate.jsonc` 加 ghcr.io 的自建映像排除、維運腳本（`scripts/ops/run-*.sh`）依環境選 registry、刪掉不再使用的 Argo CD repository 憑證 SealedSecret（`clusters/*/`；staging 在這支 PR 合併後由 Argo CD prune，prod 要等階段 E 的晉升）。`audit` 的每週排程不在這支 PR：prod 的映像還在舊 registry，掃不起來，排程留到階段 E1。

staging 用的映像（取自應用倉 `main` `4680925` 的 `build` run `46887533232`，全綠）。下表是從該 run 的日誌與應用倉的 tag 腳本取得的，不是直接問 GHCR 得來的；PR 的 `ci`（`GHCR_TOKEN` 已設）已在 GHCR 上驗過 backend 的 tag（契約 label）與 `kc`、`ci-tool` 的 digest，其餘四張（frontend、embedding、basemap、parse-worker）沒有守門檢查它們的 tag，證據是應用倉 `build` 的推送或「已在 registry」日誌，用 C1 的 `crane` 迴圈確認：

| 映像 | tag（kc、ci-tool 帶 digest） | 取得方式 |
|------|------------------------------|----------|
| backend | `bk-a40c51215145228d` | 日誌：`build-backend` 推送；`verify-deploy-contract-label` 已驗過契約 label。tag 含 base 映像的 digest，無法本機重算 |
| embedding | `emb-70a142e3b0b48800` | 日誌：內容沒變，tag 已在 GHCR（先前 `main` 的 run `46861248341` 推送）；`verify-deploy-contract-label` 已驗過 label。同 backend，無法本機重算 |
| frontend | `fe-8b4f88f038a72637` | 日誌：`build-frontend` 推送；在應用倉 `4680925` 以 `scripts/ci/build/image-content-tag.sh frontend` 重算，相同 |
| basemap | `bm-69ae02e52bfb4c8f` | 日誌：已在 GHCR（run `46860064742` 推送）；重算相同 |
| parse-worker | `pw-00cffd96c8b99628` | 日誌：`build-parse-worker` 推送；重算相同 |
| kc | `26.7.5-events-0.57@sha256:cf41730bb9cb87add0a0a9afdff3d0918ae3712997d2f076d880e2aacc409410` | 日誌：`build-kc` 推送的 manifest digest（固定 tag，每次重建都會換 digest；單平台、無 attestation，digest 就是映像本身） |
| ci-tool | `ct-8bfd7a2d44e09bea@sha256:8479ecd6e5ccd8b3c8696f7e9240a7a3c38e9cfd4e44ac5a83255bff31edb6db` | tag 重算相同；digest 取自推送它的 run `46860064742`（之後都「已在 registry」而跳過，沒有重推） |

**`ci` 的三項讀映像守門**（`Workload Connection Labels`、`App Deploy Contract`、`Pinned Image Digests Exist`）需要 `GHCR_TOKEN`：沒設或權限不夠時只有這三項紅燈（讀不到私有的 ghcr.io 映像，HTTP 403／404），渲染、schema、kubeconform、kube-linter、NetworkPolicy 等其餘守門照常綠；設好後重跑（`gh run rerun <run-id> --failed`）。綠燈代表 backend 映像帶契約 label 且清單滿足它，釘 digest 的 `kc`、`ci-tool` 在 GHCR。

### C1 前置檢查

```bash
# 1. GHCR_TOKEN（階段 A1）：classic PAT、只勾 read:packages、對 kmenv 的套件有讀權
gh secret list                                     # 預期有 GHCR_TOKEN
# 2. staging 引用的每一張映像（tag 與 digest）都要在 ghcr.io
echo "$GH_PAT" | crane auth login ghcr.io -u "$GH_USER" --password-stdin
git switch cutover/github-registry
uv run --no-project --with pyyaml python - <<'PY' | xargs -n1 crane digest
import yaml
for i in yaml.safe_load(open("apps/overlays/staging/kustomization.yaml"))["images"]:
    print(i["newName"] + ":" + i["newTag"] + ("@" + i["digest"] if i.get("digest") else ""))
PY
```

七行輸出各是一個 digest。某個 tag 查不到（`MANIFEST_UNKNOWN`）：用 `crane ls ghcr.io/kmenv/chepb-env-ai/<name>` 找 GHCR 上存在的最新 tag，改 PR 分支的 staging overlay（Image Updater 之後會接手；`ci-tool` 與 `kc` 要連 digest 一起換，`crane digest <ref>` 取值）。`kc` 的固定 tag 若已被應用倉重推（digest 與表不同），改成目前的 digest；舊 digest 仍在 GHCR 也可不改。

建立 Image Updater 的 registry 憑證（argocd namespace；細節見 [argocd-repository.md](argocd-repository.md)「建立 registry 憑證」）。**要在合併前建好**，不然合併後 Image Updater 讀不到 GHCR：

```bash
read -rp  'GitHub 使用者名稱: ' GH_USER
read -rsp 'PAT（read:packages）: ' GH_PAT; echo
kubectl --context envcite-staging -n argocd create secret docker-registry chepb-registry-ghcr \
  --docker-server=ghcr.io --docker-username="$GH_USER" --docker-password="$GH_PAT"
```

### C2 在 PR 分支補人工部分

**重新封裝 staging 的拉取憑證**：staging 所有工作負載（Deployment、CronJob、Job）的 `imagePullSecrets` 都引用同一個 `chepb-registry-secret`（namespace `chepb-staging`，SealedSecret 在 `apps/overlays/staging/sealed-secrets/`，docker-registry 型）。目前的加密內容是切換前的憑證，**沒重新封裝就合併，staging 拉不到 ghcr.io 的映像**（`ci` 看不出來：密文無法驗證）。沿用上面的 `GH_USER`、`GH_PAT`：

```bash
f=apps/overlays/staging/sealed-secrets/chepb-registry-secret.yaml
{ echo '# staging 的映像拉取憑證（所有工作負載的 imagePullSecrets 都引用它）：docker-registry 型，伺服器 ghcr.io，PAT 只勾 read:packages；輪替見 docs/argocd-repository.md。'
  kubectl create secret docker-registry chepb-registry-secret --docker-server=ghcr.io \
    --docker-username="$GH_USER" --docker-password="$GH_PAT" --namespace chepb-staging --dry-run=client -o yaml \
  | kubeseal --format yaml --namespace chepb-staging \
      --cert https://chepb-sealed-secrets-staging.envkm.thu.edu.tw/v1/cert.pem
} > "$f"
unset GH_PAT
git diff --stat -- "$f"
git commit -am "chore(staging): 拉取憑證改為 ghcr.io 的 PAT" && git push
```

推上後等 `ci-ok` 綠燈（見上：token 設好才會綠）：

```bash
gh run list --repo elihu0211/chepb-env-ai-deploy --branch cutover/github-registry --json databaseId,headSha,status,conclusion
gh run watch <run-id> --exit-status
```

### C3 合併與驗證

PR 轉 ready、合併。Argo CD 把 staging 換成 ghcr.io 的映像、新的 `chepb-registry-secret` 與 Image Updater 設定，並 prune 舊的 repository 憑證 Secret（SealedSecret 與 Deployment 在同一輪同步，pod 可能短暫 `ImagePullBackOff` 後自行恢復）：

```bash
kubectl --context envcite-staging -n chepb-staging get pods
kubectl --context envcite-staging -n chepb-staging get pods -o jsonpath='{range .items[*]}{.spec.containers[*].image}{"\n"}{end}' | tr ' ' '\n' | sort -u | grep -v '^$'
# 預期：自建映像與 kc 都是 ghcr.io/kmenv/chepb-env-ai/…（第三方元件不變）
scripts/ops/check-staging-ready.sh context envcite-staging
kubectl --context envcite-staging -n argocd logs deploy/argocd-image-updater-controller --since=10m | grep -i -E 'chepb-staging|error' | tail
```

**寫回驗證**：等應用倉下一次 `main` 建置推出新 tag，Image Updater 會往 GitHub `main` 推 `build: automatic update of chepb-apps-staging`，並觸發 `ci`：

```bash
gh api 'repos/{owner}/{repo}/commits?per_page=3' --jq '.[] | [.sha[0:7], .commit.author.name, .commit.message | split("\n")[0]] | @tsv'
gh run list --branch main --limit 3
```

合併後到階段 E1 之前**不要正式晉升 prod**（`promote-prod` 會擋下）：晉升會把 staging 的 ghcr.io 映像釘進 prod，而 prod 的拉取憑證還是舊的。`audit` 也先不要手動跑：它渲染兩區的清單，prod 的舊 registry 映像掃不起來會紅燈；排程與第一次手動執行在階段 E1 之後。

### 階段 C 回退

staging 現在讀 GitHub，所以在 GitHub 開 revert PR 還原 `cutover/github-registry`（staging 的映像、Image Updater 與拉取憑證回到舊 registry；舊 registry 與舊 deploy token 在階段 F 之前保留）。revert 也會把舊 repository 憑證的 SealedSecret 帶回來（沒有東西在用它，無害）。`argocd` 裡的 `chepb-registry-ghcr` 留著無妨。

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

順序不能反：舊倉庫一有 tag，prod 的 Argo CD 就會改指 GitHub，GitHub 必須已經有這個 tag。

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

階段 C 之後，`main` 上 prod 的映像、拉取憑證與 base 的 `kc`、`ci-tool` 仍是舊 registry（`ci/scripts/_cutover.py` 的 `PENDING_CUTOVER` 列了每個檔案與要做的事）。prod 追 tag，所以這些要先在 `main` 備妥（E1），再由一次晉升（E2）一起換過去：晉升把 staging 的 ghcr.io 映像釘 digest 寫進 prod，並帶上 `main` 當下的 base 與拉取憑證。

**前置**（全部成立才開始）：

1. 階段 C 已完成，staging 在 ghcr.io 穩定一段時間：`scripts/ops/check-staging-ready.sh context envcite-staging` 全 ✓，Image Updater 至少成功往 `main` 寫回過一次。
2. 階段 D 已完成（prod 已改讀 GitHub，切換 tag 已上線）：晉升的內容含「刪掉舊 repository 憑證」，那份憑證在 D 之前還被 prod 的 Argo CD 用來讀倉庫。
3. `GHCR_TOKEN` 已設（晉升解析 digest 與契約實檢都讀 ghcr.io）。
4. 舊 registry 與它的 deploy token 保留到階段 F：晉升失敗或回退時，prod 要靠它回到舊映像。
5. 有人能對 prod 叢集做 `kubeseal --fetch-cert --context twcc-prod`（走 Tailscale），用來封裝 prod 的拉取憑證。

### E1 把舊 registry 的引用清乾淨（PR，晉升前）

從最新的 `main` 開分支（例如 `cutover/prod-registry`）。逐項處理 `ci/scripts/_cutover.py` 的 `PENDING_CUTOVER`，每一項的說明就是要做的事；做完把清單清成 `{}`（`check-no-legacy-platform.py` 會要求逐項移除已不含舊字樣的檔案，清單清空後 `_cutover.py` 的略過與晉升的擋下一併失效）：

| 檔案 | 做什麼 |
|------|--------|
| `apps/base/kustomization.yaml` | `kc` 的 `newName` 改 `ghcr.io/kmenv/chepb-env-ai/kc`，`newTag`／`digest` 與 staging overlay 目前的相同 |
| `apps/base/stale-job-reaper/cronjob.yaml` | `ci-tool` 改 `ghcr.io/kmenv/chepb-env-ai/ci-tool:<tag>@<digest>`，與 staging overlay 目前的相同 |
| `apps/overlays/staging/kustomization.yaml` | `kc`、`ci-tool` 的 `name:` 改成上面的 ghcr.io 路徑，拿掉 `newName`（`newTag`、`digest` 不動） |
| `clusters/staging/image-updater.yaml` | `kc` 的 `manifestTargets.kustomize.name` 改成 ghcr.io 路徑，並刪掉說明「`name:` 暫時是舊路徑」的註解 |
| `apps/overlays/prod/kustomization.yaml` | 先做完上面四項，再把 prod 的 `images:` 寫成 ghcr.io 的 digest（與晉升同一支腳本）：`GHCR_TOKEN=$(gh auth token) python3 ci/release/promote-images.py apps/overlays/staging/kustomization.yaml apps/overlays/prod/kustomization.yaml`；檔內 `images:` 之外的舊路徑註解一併改掉 |
| `apps/overlays/prod/sealed-secrets/chepb-registry-secret.yaml` | 重新封裝（見下），檔頭補一行說明 |
| `renovate.jsonc` | 自建映像排除規則拿掉舊路徑那行 |
| `scripts/ops/run-force-sync-moj.sh`、`run-rename-kb-escaped-documents.sh` | `REGISTRY` 不再依環境分，兩區都用 `ghcr.io/kmenv/chepb-env-ai/backend` |
| `.github/workflows/audit.yml` | 加每週排程（`on:` 加 `schedule`，`cron: '17 18 * * 0'`＝台北週一 02:17），並更新檔頭「觸發」那段註解 |

prod 的拉取憑證（`imagePullSecrets` 用的 `chepb-registry-secret`，namespace `chepb`，SealedSecret 在 `apps/overlays/prod/sealed-secrets/`，docker-registry 型；prod 與 staging 是兩台獨立的 sealed-secrets controller，要用 prod 自己的憑證封裝）：

```bash
read -rp  'GitHub 使用者名稱: ' GH_USER
read -rsp 'PAT（read:packages）: ' GH_PAT; echo
kubeseal --fetch-cert --context twcc-prod --controller-namespace sealed-secrets > "${TMPDIR:-/tmp}/sealed-secrets-prod.pem"
f=apps/overlays/prod/sealed-secrets/chepb-registry-secret.yaml
{ echo '# prod 的映像拉取憑證（所有工作負載的 imagePullSecrets 都引用它）：docker-registry 型，伺服器 ghcr.io，PAT 只勾 read:packages；輪替見 docs/argocd-repository.md。'
  kubectl create secret docker-registry chepb-registry-secret --docker-server=ghcr.io \
    --docker-username="$GH_USER" --docker-password="$GH_PAT" --namespace chepb --dry-run=client -o yaml \
  | kubeseal --format yaml --namespace chepb --cert "${TMPDIR:-/tmp}/sealed-secrets-prod.pem"
} > "$f"
rm -f "${TMPDIR:-/tmp}/sealed-secrets-prod.pem"; unset GH_PAT
```

這個 SealedSecret 在 `main` 上不影響 prod（prod 追 tag），要等 E2 的晉升才與新映像一起進 prod：Secret 與 Deployment 同一輪同步，pod 可能短暫 `ImagePullBackOff` 後自行恢復。

`ci` 綠燈（這時 prod 的 digest 與契約也實際被驗，沒有任何略過）後合併。

### E2 晉升

先 dry-run，再正式：

```bash
gh workflow run promote-prod.yml --ref main -f dry_run=true
gh run watch "$(gh run list --workflow promote-prod.yml --limit 1 --json databaseId --jq '.[0].databaseId')" --exit-status
gh workflow run promote-prod.yml --ref main            # 正式；environment 的審核者核准後開始
```

dry-run 綠燈表示解析 digest、契約實檢、晉升 commit 的建置與部署門禁都通過，且權杖推得了 `main` 與 tag（`main` 若設了「必須經 PR」或「必要檢查」會在這裡被拒，見 [github-settings.md](github-settings.md)）。`PENDING_CUTOVER` 沒清空時，dry-run 只警告、正式晉升直接失敗（`_cutover.py --require-complete`）。正式晉升後依 [promote-prod.md](promote-prod.md)「晉升」第 3 步驗證，並確認 prod 的 pod 全部拉到 ghcr.io 的映像、舊 repository 憑證已被 prune：

```bash
kubectl --context twcc-prod -n chepb get pods -o jsonpath='{range .items[*]}{.spec.containers[*].image}{"\n"}{end}' | tr ' ' '\n' | sort -u | grep -v '^$'
kubectl --context twcc-prod -n argocd get secret -l argocd.argoproj.io/secret-type=repository
gh workflow run audit.yml --ref main     # 第一次手動跑，確認沒有掃不起來的映像（之後每週自動）
```

回退：`rollback-prod`（回到上一次晉升＝階段 D 的切換 tag 內容：映像與拉取憑證都是舊 registry 的，所以階段 F 之前要保留舊 registry 與舊 deploy token）。

## 階段 F：收尾

階段 E 穩定一段時間後：

1. 叢集端移除舊憑證：

   ```bash
   kubectl --context envcite-staging -n argocd delete secret repo-chepb-deploy chepb-registry
   kubectl --context twcc-prod -n argocd delete secret repo-chepb-deploy
   # 兩區都只剩 GitHub 的 repository Secret（階段 C 的 PR 把舊 repo 憑證的 SealedSecret 從清單拿掉：staging 在階段 C 合併後、prod 在階段 E 的晉升後由 Argo CD prune）
   kubectl --context envcite-staging -n argocd get secret -l argocd.argoproj.io/secret-type=repository
   kubectl --context twcc-prod -n argocd get secret -l argocd.argoproj.io/secret-type=repository
   ```

2. 舊倉庫：把它設成唯讀／封存、撤銷上面的 deploy key 與 token；本機 `git remote remove legacy`。
3. 刪掉 `cutover/*` 分支；`ci/scripts/_cutover.py` 的 `PENDING_CUTOVER` 此時應為空（階段 E1 清掉）；之後可以順手移除 `_cutover.py` 與各守門裡對「非 ghcr.io 的映像」的略過程式。
4. 本文件與 `docs/README.md` 的對應列可以刪除。

## 倉庫轉移到組織（KMENV）之後

倉庫網址會變，`git-source.yaml` 要走 [argocd-repository.md](argocd-repository.md)「更換 URL 形式」的兩階段（GitHub 會重新導向舊網址，但 Argo CD 的憑證與 `sourceRepos` 是逐字比對，不能靠它）。同時：

- ruleset、environment、secret、Renovate App 在組織下重建或重新安裝（[github-settings.md](github-settings.md)）。
- `GHCR_TOKEN` 可刪：在各套件 Settings → Manage Actions access 授權本庫讀取，workflow 會退回用 `GITHUB_TOKEN`。
- 設 repo variable `PROMOTERS`（擁有者變成組織後，`github.actor == github.repository_owner` 不再成立）。
