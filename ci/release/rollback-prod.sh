#!/usr/bin/env bash
set -euo pipefail

# rollback-prod：回到目前上線內容所屬那次晉升的前一次晉升。在那個 commit 上建一個更高 patch 的 prod/v* tag
# （roll-forward），Argo CD 追最高版本，建 tag 即生效。不移動、不刪除任何既有 tag（tag ruleset prod/*：禁止更新與刪除）。
# 版號規則見 ci/release/prod_tags.py 與 docs/promote-prod.md。需要環境變數 GH_TOKEN（內建 GITHUB_TOKEN，contents: write）、
# RUN_URL、GHCR_TOKEN（讀映像的 migration），以及 git 的推送憑證與提交身分（ci/release/ci-git-auth.sh 寫進 $GITHUB_ENV）。
# 建好 tag 後一併建 GitHub Release。
# 用法：rollback-prod.sh [<要回去的 tag>]。省略＝回到目前內容所屬晉升的前一次晉升；晉升後 smoke test 的自動回退
# 明確帶晉升前正在上線的 tag（verify-prod-promotion.sh）：手動回退過再晉升時，「前一次晉升」可能就是當初被退掉的壞版本。
# 建 tag 前先比對 migration（migration_gate.py，D40）：回去的版本接不上正式區現在的資料庫就 exit 4，什麼都不建。
# DB_REVISION：已由人 alembic downgrade 時，資料庫現在的 revision。
# ROLLBACK_DRY_RUN=true：只比對並印出會建什麼，不建 tag 與 Release。
# 版本標籤 app.kubernetes.io/version 是內容所屬那次晉升的版本，已在回到的 commit 裡（promote-prod 寫入）；
# 回退不產生新的標籤值，prod 上顯示的是被回到的那一版。

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# --selftest：對暫存的 git 倉庫實跑，migration_gate.py 與 gh 用假的；釘住「擋下時什麼都沒建」。
if [ "${1:-}" = "--selftest" ]; then
  T="$(mktemp -d)"
  trap 'rm -rf "$T"' EXIT
  mkdir -p "$T/ci/release" "$T/ci/scripts" "$T/bin"
  cp "$HERE"/{rollback-prod.sh,prod_tags.py,promote-images.py} "$T/ci/release/"
  cp "$HERE"/../scripts/_registry.py "$T/ci/scripts/"
  cat > "$T/ci/release/migration_gate.py" <<'PY'
import os, sys
sys.stdin.read()
open(os.environ["GATE_ARGS"], "w").write(" ".join(sys.argv[1:]))
rc = int(os.environ.get("STUB_GATE_RC", "0"))
print("比對結果", file=sys.stderr if rc else sys.stdout)
sys.exit(rc)
PY
  printf '#!/bin/sh\necho "$*" >> "%s/gh"\n' "$T" > "$T/bin/gh"
  chmod +x "$T/bin/gh"
  export PATH="$T/bin:$PATH" GATE_ARGS="$T/args" RUN_URL=run
  export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
  git init -q --bare "$T/origin"
  git init -q "$T/work"
  cd "$T/work"
  git remote add origin "$T/origin"
  mkdir -p apps/overlays/prod
  for v in 1 2; do
    printf 'images:\n  - {name: backend, newName: r/b, newTag: bk-%s}\n' "$v" > apps/overlays/prod/kustomization.yaml
    git add -A
    git commit -q -m "v0.$v.0"
    git tag -a "prod/v0.$v.0" -m "v0.$v.0"
  done
  git push -q origin --tags
  scenario() { # <名稱> <預期 exit> <預期建了新 tag 嗎 yes|no> <預期傳給比對的參數> [VAR=值...]
    local name="$1" want_rc="$2" want_tag="$3" want_args="$4" rc=0 got_tag=no
    shift 4
    rm -f "$T/gh" "$T/args"
    ( export "$@"; bash "$T/ci/release/rollback-prod.sh" prod/v0.1.0 ) > "$T/log" 2>&1 || rc=$?
    [ -z "$(git ls-remote --tags origin refs/tags/prod/v0.2.1)" ] || got_tag=yes
    if [ "$rc" != "$want_rc" ] || [ "$got_tag" != "$want_tag" ] || [ "$(cat "$T/args")" != "$want_args" ] \
      || { [ "$want_tag" = no ] && [ -e "$T/gh" ]; }; then
      echo "selftest 失敗：$name（exit $rc，預期 $want_rc；新 tag $got_tag，預期 $want_tag；參數 $(cat "$T/args")）" >&2
      cat "$T/log" >&2
      exit 1
    fi
  }
  scenario "比對擋下就不建 tag"     4 no  "rollback prod/v0.1.0" STUB_GATE_RC=4
  scenario "讀不到映像也不建 tag"   1 no  "rollback prod/v0.1.0" STUB_GATE_RC=1
  scenario "dry-run 也會比對"       4 no  "rollback prod/v0.1.0" STUB_GATE_RC=4 ROLLBACK_DRY_RUN=true
  scenario "dry-run 不建 tag"       0 no  "rollback prod/v0.1.0" ROLLBACK_DRY_RUN=true
  scenario "放行才建 tag"           0 yes "rollback prod/v0.1.0 --db-revision abc" DB_REVISION=abc
  [ "$(git rev-parse 'prod/v0.2.1^{commit}')" = "$(git rev-parse 'prod/v0.1.0^{commit}')" ] \
    || { echo "selftest 失敗：新 tag 不在要回去的 commit" >&2; exit 1; }
  grep -q '^資料庫：比對結果$' <<< "$(git tag -l --format='%(contents)' prod/v0.2.1)" \
    || { echo "selftest 失敗：tag 沒有記下比對結果" >&2; exit 1; }
  echo "[rollback-prod] selftest OK"
  exit 0
fi

TO="${1:-}"
read -r tag commit target label < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$HERE/prod_tags.py" rollback ${TO:+--to "$TO"})
read -r live _ < <(git ls-remote --tags origin 'refs/tags/prod/v*' | python3 "$HERE/prod_tags.py" current)
git fetch -q --depth=1 origin "refs/tags/${target}:refs/tags/${target}"
# 回到的 commit 裡的版本標籤必須就是它所屬那次晉升的版本（回退 tag 的內容是原晉升的，早於版本標籤的晉升沒有這個檔）。
shown="$(git show "${target}^{commit}:apps/overlays/prod/version/kustomization.yaml" 2>/dev/null | sed -n 's|^ *app.kubernetes.io/version: ||p' || true)"
# label 是 `-`＝回到的是 hotfix（它的 commit 不是任何晉升的 commit）：版本標籤是它基底那次晉升的版本，
# 以 commit 內的檔案為準，且必須是已存在的晉升 tag。
if [ "$label" = "-" ] && [ -n "$shown" ]; then
  git ls-remote --exit-code --tags origin "refs/tags/prod/${shown}" > /dev/null \
    || { echo "ERROR: ${target}（hotfix）的版本標籤是 ${shown}，但沒有 prod/${shown} 這個晉升 tag" >&2; exit 1; }
  label="prod/${shown}"
fi
[ -z "$shown" ] || [ "$shown" = "${label#prod/}" ] || { echo "ERROR: ${target} 的版本標籤是 ${shown}，應為 ${label#prod/}" >&2; exit 1; }
shown="${shown:-（該版本早於版本標籤，無）}"
schema="$(git ls-remote --tags origin 'refs/tags/prod/v*' \
  | python3 "$HERE/migration_gate.py" rollback "$target" ${DB_REVISION:+--db-revision "$DB_REVISION"})" || exit $?
if [ "${ROLLBACK_DRY_RUN:-false}" = true ]; then
  echo "dry-run：會建 ${tag} @ ${commit}（回到 ${target}，回退前 ${live}，版本標籤 ${shown}）。"
  echo "資料庫：${schema}。"
  exit 0
fi
git tag -a "$tag" "${target}^{commit}" -F - <<MSG
prod ${tag#prod/}（回退）

回到：${target}（$commit）
回退前：${live}
app.kubernetes.io/version：${shown}
資料庫：${schema}
Run: ${RUN_URL:?}
MSG
git push -q origin "refs/tags/${tag}"
NOTES="$(mktemp)"
{
  echo "## 回退 ${tag}"
  echo
  echo "- 回到：${target}（${commit}）"
  echo "- 回退前：${live}"
  echo "- app.kubernetes.io/version：${shown}"
  echo "- 資料庫：${schema}"
  echo "- Run：${RUN_URL}"
  echo
  echo "### 映像"
  echo
  git show "${target}^{commit}:apps/overlays/prod/kustomization.yaml" > "${NOTES}.k"
  python3 "$HERE/promote-images.py" --table "${NOTES}.k"
} > "$NOTES"
gh release create "$tag" --verify-tag --title "$tag" --notes-file "$NOTES" > /dev/null
echo "已回退：${tag} = ${target} 的內容（回退前 ${live}）；Argo CD 會改追這個 tag。"
