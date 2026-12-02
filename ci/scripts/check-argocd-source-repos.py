#!/usr/bin/env python3
"""
check-argocd-source-repos.py

本庫的 git URL（Argo CD 的 source repo）每個環境只在 `clusters/<env>/git-source.yaml` 寫一次，
Application／ApplicationSet／AppProject.sourceRepos 全由 `components/git-source` 灌入
（docs/decisions.md D17）。這支守門驗**渲染結果**（`kubectl kustomize clusters/<env>`），不讀原始
檔：值是 build 時才灌進去的，讀原始檔看不到最終長相。四件事：

1. 每個 Application／ApplicationSet 的 repoURL 都非空、是 git／Helm 來源 URL（base 對應欄位留空字串，
   灌值沒生效時在這裡紅燈，不會落到 Argo CD 才報 InvalidSpec）。
2. 每個 repoURL 都被該環境渲染出的 AppProject 的 `sourceRepos` 涵蓋（沒涵蓋 → Application 卡在
   `sync=Unknown`／`InvalidSpecError`，2026-11-10 prod 事故的 AppProject chepb 那一半）。
   `spec.project: default` 的物件（`chepb-root`）屬於平台層 cluster-deploy 管的 AppProject default，
   本庫看不到它的 sourceRepos，這一項略過，只做 1、3、4。
3. 同一個倉庫在一個環境內只有一種 URL 形式：`git@github.com:o/r.git`、`ssh://git@ssh.github.com:443/o/r.git`、
   `https://github.com/o/r.git` 對 Argo CD 是三個不同的來源，各自要有 repo 憑證、各自要被 project 承認。
   Application 的 repoURL 與 AppProject.sourceRepos 的列舉項一起比：project 留著舊形式也算分岔。
4. 「一處」：本庫 URL 的倉庫路徑（取自 `chepb-root` 的 repoURL）只准出現在各環境的
   `clusters/<env>/git-source.yaml`；清單樹其他 YAML 出現就失敗，並要求渲染出的 `chepb-root` repoURL
   等於該檔宣告的值。這條擋的是「有人又在 base 或 component 手寫一份」。

涵蓋判定取最嚴格的解讀（逐字相等，或 `*`／`?` 萬用字元；`!` 開頭是排除）。Argo CD 比對前會做 URL
正規化，但不能指望它：憑證要用 url 精確對得上，正規化不會把 ssh.github.com:443 與 github.com 變成同一個來源。

這支守門**看不到**叢集與平台層：repo 憑證 Secret 的 url、AppProject default 的 sourceRepos、
`argocd-ssh-known-hosts-cm` 有沒有這個 host 的 key，都不在本庫。跨倉契約的缺口與建議見 D17。

環境清單由 `clusters/*/kustomization.yaml`（排除 base）自動探索，新增環境不必登記；找不到任何環境、
或某環境渲染結果沒有 Application／AppProject 時失敗，不當成通過。

Usage:
  python3 ci/scripts/check-argocd-source-repos.py [repo_root]
  python3 ci/scripts/check-argocd-source-repos.py --selftest
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from _np_manifest_lib import kustomize_build
from _paths import manifest_files

SCRIPT_NAME = "check-argocd-source-repos"
CLUSTERS_DIR = "clusters"
BASE_DIR = "base"
SOURCE_FILE = "git-source.yaml"
SOURCE_KEY = "git-repo-url"
ROOT_APP = "chepb-root"
PLATFORM_PROJECT = "default"

_SCP_LIKE = re.compile(r"^(?:[^@/\s]+@)?[^:/\s]+:(?!//)(?P<path>\S+)$")
_URL_LIKE = re.compile(r"^(?:ssh|https?|git)://(?:[^@/\s]+@)?[^/\s]+/(?P<path>\S+)$")


def repo_identity(url: str) -> str | None:
    """URL → 倉庫路徑（小寫、去掉 `.git` 與前後斜線），與 host、port、帳號、scheme 無關。

    認得 scp 形式（`git@host:o/r.git`）與 `ssh://`、`https://`、`git://`；其他回傳 None。
    """
    m = _URL_LIKE.match(url) or _SCP_LIKE.match(url)
    if not m:
        return None
    path = m.group("path").strip("/").lower()
    if path.endswith(".git"):
        path = path[: -len(".git")]
    return path or None


def pattern_matches(pattern: str, url: str) -> bool:
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, url) is not None


def project_permits(patterns: list[str], url: str) -> bool:
    """AppProject.sourceRepos 的語意：`!` 開頭的項目是排除，任何一條排除命中就拒絕。"""
    if any(p.startswith("!") and pattern_matches(p[1:], url) for p in patterns):
        return False
    return any(not p.startswith("!") and pattern_matches(p, url) for p in patterns)


def _template_spec(doc: dict[str, Any]) -> dict[str, Any]:
    """Application 的 spec，或 ApplicationSet 的 template.spec。"""
    spec = doc.get("spec") or {}
    if doc.get("kind") == "ApplicationSet":
        return (spec.get("template") or {}).get("spec") or {}
    return spec


def _generator_repo_urls(generators: Any) -> list[str]:
    """ApplicationSet 的 git generator 也會讀倉庫（走 matrix／merge 巢狀）。"""
    urls: list[str] = []
    for g in generators or []:
        if not isinstance(g, dict):
            continue
        git = g.get("git")
        if isinstance(git, dict) and "repoURL" in git:
            urls.append(git.get("repoURL"))
        for nested in ("matrix", "merge"):
            urls += _generator_repo_urls((g.get(nested) or {}).get("generators"))
    return urls


def collect_sources(docs: list[dict[str, Any]]) -> list[tuple[str, str, Any]]:
    """所有 Application／ApplicationSet 讀取來源：[(標籤, project, repoURL)]。repoURL 照原樣（可能缺漏）。"""
    out: list[tuple[str, str, Any]] = []
    for doc in docs:
        kind = doc.get("kind")
        if kind not in ("Application", "ApplicationSet"):
            continue
        name = (doc.get("metadata") or {}).get("name", "?")
        spec = _template_spec(doc)
        project = str(spec.get("project") or "")
        sources = [spec["source"]] if isinstance(spec.get("source"), dict) else list(spec.get("sources") or [])
        for i, src in enumerate(sources):
            out.append((f"{kind}/{name} source[{i}]", project, (src or {}).get("repoURL")))
        if kind == "ApplicationSet":
            for url in _generator_repo_urls((doc.get("spec") or {}).get("generators")):
                out.append((f"ApplicationSet/{name} git generator", project, url))
    return out


def project_source_repos(docs: list[dict[str, Any]]) -> dict[str, list[Any]]:
    return {
        (d.get("metadata") or {}).get("name", "?"): list((d.get("spec") or {}).get("sourceRepos") or [])
        for d in docs
        if d.get("kind") == "AppProject"
    }


def check_env(env: str, docs: list[dict[str, Any]]) -> list[str]:
    """一個環境的渲染結果：規則 1～3。"""
    errs: list[str] = []
    sources = collect_sources(docs)
    projects = project_source_repos(docs)
    if not sources:
        return [f"{env}: 渲染結果沒有任何 Application／ApplicationSet（守門會空轉）"]
    if not projects:
        return [f"{env}: 渲染結果沒有任何 AppProject（沒有白名單可驗，守門會空轉）"]

    literals: dict[str, set[str]] = {}  # 倉庫路徑 → 出現過的 URL 形式

    def note(where: str, url: Any) -> bool:
        if not isinstance(url, str) or not url.strip():
            errs.append(f"{env}: {where} 的 repoURL／sourceRepos 項目是空的（base 的留空字串沒被環境的 git-source.yaml 灌值）")
            return False
        ident = repo_identity(url)
        if ident is None:
            if "*" not in url and not url.startswith("!"):
                errs.append(f"{env}: {where} 的 `{url}` 不是 git／Helm 來源 URL")
            return False
        literals.setdefault(ident, set()).add(url)
        return True

    for proj, repos in sorted(projects.items()):
        for url in repos:
            if isinstance(url, str) and ("*" in url or url.startswith("!")):
                continue  # 萬用字元與排除項不是具體來源，不參與「同一倉庫一種形式」
            note(f"AppProject/{proj}.sourceRepos", url)

    for where, project, url in sources:
        if not note(where, url):
            continue
        if project == PLATFORM_PROJECT:
            continue  # 平台層的 AppProject default，本庫看不到它的 sourceRepos
        if not project or "{{" in project:
            errs.append(f"{env}: {where} 的 spec.project `{project}` 無法靜態解析，沒辦法對應白名單")
        elif project not in projects:
            errs.append(f"{env}: {where} 的 spec.project `{project}` 在渲染結果裡沒有對應的 AppProject")
        elif not project_permits([p for p in projects[project] if isinstance(p, str)], url):
            errs.append(
                f"{env}: {where} 的 repoURL `{url}` 不在 AppProject `{project}` 的 sourceRepos 內"
                f"（Application 會卡在 sync=Unknown／InvalidSpecError）"
            )

    for ident, forms in sorted(literals.items()):
        if len(forms) > 1:
            errs.append(
                f"{env}: 倉庫 `{ident}` 在同一環境有 {len(forms)} 種 URL 形式：{'、'.join(sorted(forms))}"
                f"——Argo CD 視為不同來源，各自要有 repo 憑證與 project 承認；只能留一種"
            )
    return errs


def root_repo_url(docs: list[dict[str, Any]]) -> str | None:
    for doc in docs:
        if doc.get("kind") == "Application" and (doc.get("metadata") or {}).get("name") == ROOT_APP:
            src = (doc.get("spec") or {}).get("source") or {}
            url = src.get("repoURL")
            return url if isinstance(url, str) else None
    return None


def declared_url(text: str) -> str | None:
    """`clusters/<env>/git-source.yaml` 宣告的 git-repo-url。"""
    for doc in yaml.safe_load_all(text):
        if isinstance(doc, dict) and doc.get("kind") == "ConfigMap" and (doc.get("metadata") or {}).get("name") == "git-source":
            value = (doc.get("data") or {}).get(SOURCE_KEY)
            return value if isinstance(value, str) else None
    return None


def literal_hits(files: dict[str, str], identity: str, allowed: set[str]) -> list[str]:
    """規則 4：清單樹裡，除了 allowed 之外，哪些檔案寫出了本庫的倉庫路徑。"""
    return [rel for rel, text in sorted(files.items()) if rel not in allowed and identity in text.lower()]


def discover_envs(root: Path) -> list[str]:
    return sorted(p.parent.name for p in (root / CLUSTERS_DIR).glob("*/kustomization.yaml") if p.parent.name != BASE_DIR)


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    root = Path(args[0] if args else ".").resolve()
    envs = discover_envs(root)
    errs: list[str] = []
    if not envs:
        print(f"[{SCRIPT_NAME}] ERROR: {root}/{CLUSTERS_DIR}/*/kustomization.yaml 找不到任何環境（守門會空轉）", file=sys.stderr)
        return 1

    identities: dict[str, str] = {}
    allowed_files: set[str] = set()
    for env in envs:
        env_dir = Path(CLUSTERS_DIR) / env
        docs = kustomize_build(str(root / env_dir))
        errs += check_env(env, docs)

        source_file = env_dir / SOURCE_FILE
        allowed_files.add(str(source_file))
        url = root_repo_url(docs)
        declared = declared_url((root / source_file).read_text(encoding="utf-8")) if (root / source_file).is_file() else None
        if declared is None:
            errs.append(f"{env}: {source_file} 缺少，或沒有 ConfigMap git-source 的 data.{SOURCE_KEY}（每個環境必須自己宣告本庫 URL）")
        elif url != declared:
            errs.append(f"{env}: 渲染出的 {ROOT_APP} repoURL `{url}` 不等於 {source_file} 宣告的 `{declared}`（灌值沒生效）")
        ident = repo_identity(url) if url else None
        if ident is None:
            errs.append(f"{env}: 找不到 {ROOT_APP} 的 repoURL，無法確定本庫的倉庫路徑")
        else:
            identities[env] = ident

    if len(set(identities.values())) > 1:
        errs.append(f"各環境的本庫倉庫路徑不一致：{identities}")
    elif identities:
        identity = next(iter(identities.values()))
        files = {str(p.relative_to(root)): p.read_text(encoding="utf-8") for p in manifest_files(root)}
        for rel in literal_hits(files, identity, allowed_files):
            errs.append(
                f"{rel} 寫出了本庫的倉庫路徑 `{identity}`：本庫 URL 只准出現在各環境的 clusters/<env>/{SOURCE_FILE}，"
                f"其餘欄位由 components/git-source 灌入（docs/decisions.md D17）"
            )

    for e in errs:
        print(f"[{SCRIPT_NAME}] ERROR: {e}", file=sys.stderr)
    if errs:
        return 1
    print(
        f"[{SCRIPT_NAME}] ✓ {'、'.join(envs)}：所有 repoURL 都被該環境 AppProject 的 sourceRepos 涵蓋，"
        f"同一倉庫只有一種 URL 形式，本庫 URL 只出現在各環境的 {SOURCE_FILE}"
    )
    return 0


def _selftest() -> int:
    alt = "ssh://git@ssh.github.com:443/elihu0211/chepb-env-ai-deploy.git"
    scp = "git@github.com:elihu0211/chepb-env-ai-deploy.git"
    helm = "https://langfuse.github.io/langfuse-k8s"

    # URL 解析：各種形式指向同一個倉庫路徑；Helm 與壞值。
    assert repo_identity(alt) == repo_identity(scp) == "elihu0211/chepb-env-ai-deploy"
    assert repo_identity("https://GitHub.com/Elihu0211/chepb-env-ai-deploy") == "elihu0211/chepb-env-ai-deploy"
    assert repo_identity(helm) == "langfuse-k8s"
    assert repo_identity("") is None and repo_identity("not a url") is None

    # 白名單語意：逐字、萬用字元、排除。
    assert project_permits([scp, helm], scp) and not project_permits([scp, helm], alt)
    assert project_permits(["https://*"], helm) and project_permits(["*"], alt)
    assert not project_permits(["*", "!" + alt], alt) and project_permits(["*", "!" + alt], scp)
    assert not project_permits([], scp)

    def app(name: str, url: Any, project: str = "chepb") -> dict[str, Any]:
        return {"kind": "Application", "metadata": {"name": name}, "spec": {"project": project, "source": {"repoURL": url}}}

    def multi(name: str, *urls: Any) -> dict[str, Any]:
        return {"kind": "Application", "metadata": {"name": name}, "spec": {"project": "chepb", "sources": [{"repoURL": u} for u in urls]}}

    def appset(url: Any, project: str = "chepb", generators: Any = None) -> dict[str, Any]:
        return {
            "kind": "ApplicationSet",
            "metadata": {"name": "chepb-apps"},
            "spec": {"generators": generators or [{"list": {"elements": []}}], "template": {"spec": {"project": project, "source": {"repoURL": url}}}},
        }

    def proj(*repos: Any, name: str = "chepb") -> dict[str, Any]:
        return {"kind": "AppProject", "metadata": {"name": name}, "spec": {"sourceRepos": list(repos)}}

    good = [
        proj(scp, helm),
        app(ROOT_APP, scp, project=PLATFORM_PROJECT),
        appset(scp),
        multi("langfuse-prod-helm", scp, helm),
    ]
    assert check_env("prod", good) == []

    # 事故重演：AppProject 只剩 altssh，Application 仍是 git@ 形式 → 兩種形式＋未涵蓋，都要擋。
    incident = [proj(alt, helm), app(ROOT_APP, alt, project=PLATFORM_PROJECT), appset(alt), multi("langfuse-prod-helm", scp, helm)]
    msgs = "\n".join(check_env("prod", incident))
    assert "不在 AppProject `chepb` 的 sourceRepos 內" in msgs and "2 種 URL 形式" in msgs, msgs

    # 灌值沒生效：留空字串、缺欄位。
    assert any("是空的" in e for e in check_env("x", [proj("", helm), app(ROOT_APP, "", PLATFORM_PROJECT), appset(scp)]))
    assert any("是空的" in e for e in check_env("x", [proj(scp), appset(None)]))
    assert any("不是 git" in e for e in check_env("x", [proj(scp), appset("garbage")]))

    # project：default 略過涵蓋（仍檢查非空與形式）；未知、樣板化的 project 要擋。
    assert check_env("x", [proj(scp), app(ROOT_APP, scp, PLATFORM_PROJECT)]) == [], "default project 的來源不在本庫白名單檢查範圍"
    assert any("2 種 URL 形式" in e for e in check_env("x", [proj(scp), app(ROOT_APP, alt, PLATFORM_PROJECT)])), "root 與 project 形式不同仍算分岔"
    assert any("沒有對應的 AppProject" in e for e in check_env("x", [proj(scp), app("a", scp, "nope")]))
    assert any("無法靜態解析" in e for e in check_env("x", [proj(scp), appset(scp, project="{{.proj}}")]))

    # 守門空轉：沒有 Application、沒有 AppProject。
    assert check_env("x", [proj(scp)]) and check_env("x", [appset(scp)])
    assert check_env("x", [{"kind": "ConfigMap"}])

    # AppProject 只列舉另一種形式（stale 項目）也算分岔；萬用字元與排除項不參與。
    assert any("2 種 URL 形式" in e for e in check_env("x", [proj(scp, alt, helm), appset(scp)]))
    assert check_env("x", [proj(scp, "https://langfuse.github.io/*", "!" + alt), appset(scp)]) == []

    # git generator 也會讀倉庫：讀的形式不同、或沒被承認，都要擋。
    gen = [{"matrix": {"generators": [{"git": {"repoURL": alt}}]}}]
    assert any("不在 AppProject" in e for e in check_env("x", [proj(scp), appset(scp, generators=gen)]))

    # root 與宣告檔。
    assert root_repo_url(good) == scp and root_repo_url([proj(scp)]) is None
    cm = f"apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: git-source\ndata:\n  {SOURCE_KEY}: {scp}\n"
    assert declared_url(cm) == scp and declared_url("kind: ConfigMap\nmetadata: {name: other}\n") is None

    # 規則 4：只准出現在宣告檔。
    files = {
        "clusters/prod/git-source.yaml": f"git-repo-url: {scp}",
        "clusters/base/appset-chepb-apps.yaml": f"repoURL: {alt.upper()}",
        "apps/base/x.yaml": "name: other",
    }
    assert literal_hits(files, "elihu0211/chepb-env-ai-deploy", {"clusters/prod/git-source.yaml"}) == ["clusters/base/appset-chepb-apps.yaml"]
    assert literal_hits({"clusters/prod/git-source.yaml": scp}, "elihu0211/chepb-env-ai-deploy", {"clusters/prod/git-source.yaml"}) == []

    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
