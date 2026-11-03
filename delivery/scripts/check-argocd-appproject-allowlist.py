#!/usr/bin/env python3
"""
check-argocd-appproject-allowlist.py
=====================================
每個 `infra/k8s/argocd/application-*.yaml` / `appset-*.yaml` 的
source repoURL 與 destination namespace，必須已經在它自己
`spec.project` 指到的那個 `appproject-*.yaml`（`infra/k8s/argocd/` 底下
每個 AppProject 各一份 YAML，2026-08-31 從單一巨型 appproject-chepb.yaml
拆成 4 份）的 `sourceRepos`/`destinations` 白名單內，否則 Application
部署後會卡在 `sync=Unknown`（`InvalidSpecError`）。

這個問題 kubeconform / kustomize build 完全測不出來——manifest 本身語法
正確，只有 ArgoCD 實際 reconcile 才會浮現（Reloader !3513 合併後才發現
的真實案例）。這支檢查在 MR 階段就攔下來。

AppProject 有兩道平行的閘門，兩道都會讓 sync 整批失敗：
1. `sourceRepos`/`destinations`——repoURL 與 namespace（症狀 `sync=Unknown`）。
2. `*ResourceWhitelist`——資源**類型**（症狀 `is not permitted in project`）。

2026-09-03 事故即為第 2 道：`RateLimitPolicy` 的 manifest 先合併、AppProject
的白名單後補，中間的時序窗口讓 staging/prod 同時卡在 OutOfSync。這支腳本原本
只涵蓋第 1 道，所以攔不到；現在兩道都檢查。

資源類型要沿著 kustomize 的 resources／components／bases 走進 base，不能只
rglob Application 的 source path。2026-10-10 的 `keda.sh/ScaledObject` 寫在
`apps/base/backend/`，overlay 目錄裡沒有那份 YAML，舊掃描綠燈放行，
`chepb-apps-staging` 仍被 Argo CD 整批拒絕。

涵蓋範圍：
- `Application`：依 `spec.project` 找到對應的 AppProject，檢查
  `spec.source`（單一）或 `spec.sources`（陣列）的每個 `repoURL`；
  `spec.destination.namespace`；以及 source path 底下所有 manifest 的
  `apiVersion`/`kind` 是否都在該 project 的資源白名單內。
- `ApplicationSet`：`spec.template.spec.project` 同上找對應 AppProject，
  `spec.template.spec.source(s)` 同上；destination 若含 Go template
  （`{{...}}`）則略過 namespace 檢查（無法在不執行 generator 的情況下
  解出實際值），僅檢查 repoURL。

執行：
    python3 infra/delivery/scripts/check-argocd-appproject-allowlist.py <root>
    python3 infra/delivery/scripts/check-argocd-appproject-allowlist.py .

依賴：PyYAML
"""

from __future__ import annotations

import pathlib
import sys
from typing import Any

import yaml

ARGOCD_DIR = "infra/k8s/argocd"
CLUSTERS_DIR = "infra/k8s/argocd-clusters"
APPPROJECT_FILE_PREFIX = "appproject-"


def load_docs(path: pathlib.Path) -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]


def load_appprojects(root: pathlib.Path) -> dict[str, tuple[set[str], set[str]]]:
    """回傳 {project_name: (sourceRepos, destination namespaces)}，涵蓋
    infra/k8s/argocd/ 底下所有 appproject-*.yaml（不管有幾份，都自動收進來，
    之後再拆/合併 AppProject 不需要改這支腳本）。"""
    projects: dict[str, tuple[set[str], set[str]]] = {}
    for path in sorted((root / ARGOCD_DIR).glob(f"{APPPROJECT_FILE_PREFIX}*.yaml")):
        docs = load_docs(path)
        proj = next(d for d in docs if d.get("kind") == "AppProject")
        name = proj["metadata"]["name"]
        spec = proj.get("spec", {})
        repos = set(spec.get("sourceRepos", []))
        namespaces = {
            d["namespace"] for d in spec.get("destinations", []) if "namespace" in d
        }
        projects[name] = (repos, namespaces)
    return projects


def load_project_resource_allowlists(
    root: pathlib.Path,
) -> dict[str, set[tuple[str, str]]]:
    """回傳 {project_name: {(group, kind), ...}}，合併 namespace 與 cluster 兩份白名單。

    AppProject 的 `*ResourceWhitelist` 是跟 sourceRepos/destinations 平行的另一道
    閘門：資源**類型**沒被放行，ArgoCD 會拒絕整批 sync。group 空字串代表核心 API
    group（v1 的 Service/ConfigMap 等）；`'*'` 是萬用。
    """
    out: dict[str, set[tuple[str, str]]] = {}
    for path in sorted((root / ARGOCD_DIR).glob(f"{APPPROJECT_FILE_PREFIX}*.yaml")):
        proj = next(d for d in load_docs(path) if d.get("kind") == "AppProject")
        spec = proj.get("spec", {})
        allowed: set[tuple[str, str]] = set()
        for key in ("namespaceResourceWhitelist", "clusterResourceWhitelist"):
            for e in spec.get(key) or []:
                allowed.add((e.get("group", ""), e.get("kind", "")))
        out[proj["metadata"]["name"]] = allowed
    return out


def resource_allowed(allowed: set[tuple[str, str]], group: str, kind: str) -> bool:
    for g, k in allowed:
        if g in ("*", group) and k in ("*", kind):
            return True
    return False


def _api_group(api: str) -> str:
    return api.split("/")[0] if "/" in api else ""


def _doc_identity(doc: dict[str, Any]) -> tuple[str, str, str] | None:
    """(group, kind, name)。Kustomization 本身不是被部署的資源。"""
    if not isinstance(doc, dict):
        return None
    kind = doc.get("kind")
    api = doc.get("apiVersion") or ""
    if not kind or not api or kind == "Kustomization":
        return None
    name = (doc.get("metadata") or {}).get("name") or ""
    return (_api_group(api), kind, str(name))


def _load_yaml_docs(path: pathlib.Path) -> list[dict[str, Any]]:
    try:
        return [d for d in load_docs(path) if isinstance(d, dict)]
    except yaml.YAMLError:
        return []  # 含 Go template 的檔案不是這支檢查的目標


def _patch_documents(patch: Any) -> list[dict[str, Any]]:
    """kustomize 的 patch 可能是 strategic-merge 字串，或 JSON6902 的 op 陣列。"""
    if isinstance(patch, dict):
        return [patch]
    if not isinstance(patch, str):
        return []
    try:
        return [d for d in yaml.safe_load_all(patch) if isinstance(d, dict)]
    except yaml.YAMLError:
        return []


def _is_local_kustomize_ref(item: Any) -> bool:
    return (
        isinstance(item, str)
        and bool(item)
        and "://" not in item
        and not item.startswith("git::")
    )


def _inside_repo(root: pathlib.Path, path: pathlib.Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return False
    return True


def _delete_targets(
    kpath: pathlib.Path, root: pathlib.Path
) -> set[tuple[str, str, str]]:
    """這份 kustomization 用 `$patch: delete` 拿掉的 (group, kind, name)。

    沒有 metadata.name 的刪除認不出是哪一份，不列入（寧可多要求白名單）。
    """
    try:
        raw = yaml.safe_load(kpath.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return set()
    if not isinstance(raw, dict):
        return set()

    docs: list[dict[str, Any]] = []
    patch_files: list[pathlib.Path] = []
    for entry in raw.get("patches") or []:
        if isinstance(entry, str):
            patch_files.append((kpath.parent / entry).resolve())
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("path"):
            patch_files.append((kpath.parent / str(entry["path"])).resolve())
        if "patch" in entry:
            docs.extend(_patch_documents(entry["patch"]))
    for key in ("patchesStrategicMerge", "patchesJson6902"):
        for entry in raw.get(key) or []:
            if isinstance(entry, str):
                patch_files.append((kpath.parent / entry).resolve())
            elif isinstance(entry, dict) and entry.get("path"):
                patch_files.append((kpath.parent / str(entry["path"])).resolve())
    for path in patch_files:
        if path.is_file() and _inside_repo(root, path):
            docs.extend(_load_yaml_docs(path))

    deleted: set[tuple[str, str, str]] = set()
    for doc in docs:
        if doc.get("$patch") != "delete":
            continue
        ident = _doc_identity(doc)
        if ident is not None and ident[2]:
            deleted.add(ident)
    return deleted


def _resource_ids(path: pathlib.Path) -> list[tuple[str, str, str]]:
    if path.name == "kustomization.yaml" or not path.is_file():
        return []
    out: list[tuple[str, str, str]] = []
    for doc in _load_yaml_docs(path):
        ident = _doc_identity(doc)
        if ident is not None:
            out.append(ident)
    return out


def kinds_under(root: pathlib.Path, rel_path: str) -> set[tuple[str, str, str]]:
    """掃一個 source path 會部署的 manifest，取出 (group, kind, 檔案相對路徑)。

    目錄裡有 kustomization.yaml 時，沿著 resources／components／bases 走進
    repo 內的相對路徑。Application 的 source path 通常是 overlay，真正的
    kind 寫在 base／component，只 rglob overlay 目錄會漏（2026-10-10：
    `keda.sh/ScaledObject` 在 `apps/base/backend/scaledobject.yaml`，
    overlay 只有 kustomization 裡的 patch target，守門綠燈、Argo CD 拒絕 sync）。

    `$patch: delete` 掉的資源不計入。

    仍不是完備證明：helmCharts、configMapGenerator 產出的新型別、遠端 base
    看不到。抓得到的一定擋下。
    """
    root_resolved = root.resolve()
    base = (root_resolved / rel_path).resolve()
    if not base.is_dir():
        return set()
    if not (base / "kustomization.yaml").is_file():
        return _kinds_rglob(root_resolved, base)

    # (group, kind, name) -> 第一個宣告它的檔案
    resources: dict[tuple[str, str, str], str] = {}
    deletes: set[tuple[str, str, str]] = set()
    seen: set[pathlib.Path] = set()

    def add_file(path: pathlib.Path) -> None:
        if not _inside_repo(root_resolved, path):
            return
        rel = str(path.resolve().relative_to(root_resolved))
        for ident in _resource_ids(path):
            resources.setdefault(ident, rel)

    def walk(directory: pathlib.Path) -> None:
        directory = directory.resolve()
        if directory in seen or not _inside_repo(root_resolved, directory):
            return
        kpath = directory / "kustomization.yaml"
        if not kpath.is_file():
            if directory.is_dir():
                for path in sorted(directory.rglob("*.yaml")):
                    add_file(path)
            return
        seen.add(directory)
        try:
            raw = yaml.safe_load(kpath.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            return
        if not isinstance(raw, dict):
            return
        deletes.update(_delete_targets(kpath, root_resolved))
        for key in ("resources", "components", "bases"):
            for item in raw.get(key) or []:
                if not _is_local_kustomize_ref(item):
                    continue
                target = (directory / item).resolve()
                if not _inside_repo(root_resolved, target):
                    continue
                if target.is_dir():
                    walk(target)
                else:
                    add_file(target)

    walk(base)
    return {
        (group, kind, rel)
        for (group, kind, name), rel in resources.items()
        if (group, kind, name) not in deletes
    }


def _kinds_rglob(root: pathlib.Path, base: pathlib.Path) -> set[tuple[str, str, str]]:
    """沒有 kustomization.yaml 的目錄：維持原本的整樹掃描。"""
    found: set[tuple[str, str, str]] = set()
    for path in sorted(base.rglob("*.yaml")):
        rel = str(path.relative_to(root))
        for group, kind, _name in _resource_ids(path):
            found.add((group, kind, rel))
    return found


def sources_of(spec: dict[str, Any]) -> list[dict[str, Any]]:
    if "source" in spec:
        return [spec["source"]]
    if "sources" in spec:
        return spec["sources"]
    return []


def check_spec(
    spec: dict[str, Any],
    label: str,
    projects: dict[str, tuple[set[str], set[str]]],
    allow_templated_namespace: bool,
) -> list[str]:
    errors = []
    project_name = spec.get("project")
    if not project_name:
        errors.append(f"{label}: 缺少 spec.project")
        return errors
    if project_name == "default":
        # chepb-root 用叢集自帶的 default AppProject（非這個目錄管理，不在
        # appproject-*.yaml 白名單檢查範圍內，見 application-chepb-root.yaml）。
        return errors
    if project_name not in projects:
        errors.append(
            f"{label}: spec.project '{project_name}' 找不到對應的 "
            f"appproject-{project_name}.yaml（或該 AppProject 的 metadata.name 對不上）"
        )
        return errors
    allowed_repos, allowed_namespaces = projects[project_name]

    for src in sources_of(spec):
        repo = src.get("repoURL")
        if repo and repo not in allowed_repos:
            errors.append(
                f"{label}: repoURL '{repo}' 不在 project '{project_name}' 的 sourceRepos 白名單內"
            )

    ns = spec.get("destination", {}).get("namespace")
    if ns and not (allow_templated_namespace and "{{" in ns):
        if ns not in allowed_namespaces:
            errors.append(
                f"{label}: destination namespace '{ns}' 不在 project '{project_name}' 的 destinations 白名單內"
            )
    return errors


def resolved_paths(doc: dict[str, Any]) -> list[str]:
    """取出一個 Application／ApplicationSet 實際會部署的 source path（靜態可解者）。

    ApplicationSet 的 `path: {{.path}}` 要配合 list generator 的 elements 才解得出
    真實目錄——`chepb-apps` 正是這個形狀，不展開就掃不到它底下的資源。其他
    generator（cluster/git 等）無法在不執行的情況下解出，略過。
    """
    spec = doc.get("spec", {})
    if doc.get("kind") == "Application":
        return [s["path"] for s in sources_of(spec) if s.get("path")]

    tmpl = spec.get("template", {}).get("spec", {})
    tmpl_paths = [s.get("path", "") for s in sources_of(tmpl)]
    elements: list[dict[str, Any]] = []
    for g in spec.get("generators", []) or []:
        elements.extend(g.get("list", {}).get("elements", []) or [])

    out: list[str] = []
    for tp in tmpl_paths:
        if not tp:
            continue
        if "{{" not in tp:
            out.append(tp)
            continue
        for el in elements:
            resolved = tp
            for k, v in el.items():
                resolved = resolved.replace("{{." + k + "}}", str(v)).replace(
                    "{{" + k + "}}", str(v)
                )
            if "{{" not in resolved:
                out.append(resolved)
    return out


def check_resource_kinds(
    root: pathlib.Path,
    doc: dict[str, Any],
    label: str,
    allowlists: dict[str, set[tuple[str, str]]],
) -> list[str]:
    spec = doc.get("spec", {})
    project = (
        spec.get("project")
        if doc.get("kind") == "Application"
        else spec.get("template", {}).get("spec", {}).get("project")
    )
    if not project or project not in allowlists:
        return []  # project 名稱本身的檢查由既有的 check_spec 負責
    allowed = allowlists[project]
    errs: list[str] = []
    seen: set[tuple[str, str]] = set()
    for path in resolved_paths(doc):
        for group, kind, where in sorted(kinds_under(root, path)):
            if (group, kind) in seen or resource_allowed(allowed, group, kind):
                continue
            seen.add((group, kind))
            gk = f"{group}:{kind}" if group else kind
            errs.append(
                f"{label}: {where} 用了 {gk}，但不在 project '{project}' 的 "
                f"namespaceResourceWhitelist／clusterResourceWhitelist 內——"
                f"ArgoCD 會整批拒絕 sync（'is not permitted in project'）。"
            )
    return errs


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    projects = load_appprojects(root)
    resource_allowlists = load_project_resource_allowlists(root)

    errors: list[str] = []
    argocd_dir = root / ARGOCD_DIR
    # 站台專屬 Application（infra/k8s/argocd-clusters/<站>/application-*.yaml，如各站的 Langfuse）
    # 與共用的 argocd/ 同等受檢：它們的 repoURL／namespace 一樣要先進 appproject 白名單。
    # 這些檔案的 repoURL 必須直接寫真值，不可依賴 kustomize replacements 注入的佔位值，
    # 否則靜態掃描會誤判。

    file_count = 0
    scanned = sorted(argocd_dir.glob("*.yaml")) + sorted(
        (root / CLUSTERS_DIR).glob("*/application-*.yaml")
    )
    for path in scanned:
        if path.name.startswith(APPPROJECT_FILE_PREFIX):
            continue
        file_count += 1
        for doc in load_docs(path):
            kind = doc.get("kind")
            name = doc.get("metadata", {}).get("name", "?")
            if kind == "Application":
                spec = doc.get("spec", {})
                errors += check_spec(
                    spec,
                    f"{path.name} (Application/{name})",
                    projects,
                    allow_templated_namespace=False,
                )
                errors += check_resource_kinds(
                    root,
                    doc,
                    f"{path.name} (Application/{name})",
                    resource_allowlists,
                )
            elif kind == "ApplicationSet":
                tmpl_spec = doc.get("spec", {}).get("template", {}).get("spec", {})
                errors += check_spec(
                    tmpl_spec,
                    f"{path.name} (ApplicationSet/{name} template)",
                    projects,
                    allow_templated_namespace=True,
                )
                errors += check_resource_kinds(
                    root,
                    doc,
                    f"{path.name} (ApplicationSet/{name})",
                    resource_allowlists,
                )

    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        print(
            "\n新增 Application 用到新的外部 Helm repo 或新 namespace 時，"
            "須同步把它加進該 Application spec.project 對應的 appproject-*.yaml 的"
            " sourceRepos/destinations，否則部署後 Application 會卡在 sync=Unknown。",
            file=sys.stderr,
        )
        return 1

    print(
        f"OK: 所有 Application/ApplicationSet 的 repoURL/namespace/資源類型都在自己 "
        f"spec.project 對應的 AppProject 白名單內（{file_count} 個檔案，"
        f"{len(projects)} 個 AppProject：{', '.join(sorted(projects))}）"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
