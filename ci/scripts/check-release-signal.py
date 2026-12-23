#!/usr/bin/env python3
"""「這一版換好了」的訊號必須真的在換好之後才出現，而且就是 promote-prod 在等的那個路徑（D41）。

訊號由兩個 PostSync hook 組成：Job chepb-rollout-verify 確認後端、前端與 Keycloak 都換好，之後的 wave 才套用
HTTPRoute chepb-prod-release，由閘道對 /-/release/<版本> 回 204。下面任何一項跑掉，kustomize 照樣建置成功，
但 smoke test 會太早開始、測到舊版而通過，或永遠等不到：

  - 兩者都是 PostSync hook，HTTPRoute 的 wave 在 Job 之後；
  - HTTPRoute 下次同步前才刪（BeforeHookCreation），不能成功後就刪；
  - 路徑是完全比對的「smoke_prod.py 的 RELEASE_PATH＋這次的版本標籤」，回 204；
  - Job 檢查的工作負載都在清單裡，而且 Role 准它讀。

Usage:
  python3 ci/scripts/check-release-signal.py
  python3 ci/scripts/check-release-signal.py --selftest
"""

from __future__ import annotations

import copy
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1] / "release"))
from _np_manifest_lib import APP_OVERLAYS, kustomize_build
from _paths import REPO_ROOT
from smoke_prod import RELEASE_PATH

SCRIPT_NAME = "check-release-signal"
PROD = "apps/overlays/prod"
JOB = "chepb-rollout-verify"
ROUTE = "chepb-prod-release"
MUST_VERIFY = {"deployment/chepb-backend", "deployment/chepb-frontend", "statefulset/chepb-keycloak"}
VERSION_LABEL = "app.kubernetes.io/version"
Doc = dict[str, Any]


def _find(docs: list[Doc], kind: str, name: str) -> Doc | None:
    return next((d for d in docs if d.get("kind") == kind and d["metadata"].get("name") == name), None)


def _annotation(doc: Doc, key: str) -> str:
    return str((doc["metadata"].get("annotations") or {}).get(f"argocd.argoproj.io/{key}", ""))


def _wave(doc: Doc) -> int:
    return int(_annotation(doc, "sync-wave") or 0)


def check_job(docs: list[Doc]) -> list[str]:
    job = _find(docs, "Job", JOB)
    if job is None:
        return [f"沒有 Job/{JOB}"]
    errs = []
    if _annotation(job, "hook") != "PostSync":
        errs.append(f"Job/{JOB} 必須是 PostSync hook")
    script = "\n".join(job["spec"]["template"]["spec"]["containers"][0].get("command") or [])
    checked = set(re.findall(r"\b(?:deployment|statefulset)/[a-z0-9-]+", script))
    if missing := MUST_VERIFY - checked:
        errs.append(f"Job/{JOB} 沒有檢查 {'、'.join(sorted(missing))}")
    role = _find(docs, "Role", JOB) or {}
    allowed = {
        f"{resource.removesuffix('s')}/{name}"
        for rule in role.get("rules") or []
        for resource in rule.get("resources") or []
        for name in rule.get("resourceNames") or []
        if {"get", "list", "watch"} <= set(rule.get("verbs") or [])
    }
    kinds = {"deployment": "Deployment", "statefulset": "StatefulSet"}
    for workload in sorted(checked):
        kind, name = workload.split("/")
        if _find(docs, kinds[kind], name) is None:
            errs.append(f"Job/{JOB} 檢查的 {workload} 不在清單裡")
        if workload not in allowed:
            errs.append(f"Role/{JOB} 沒有准它讀 {workload}")
    return errs


def check_route(docs: list[Doc]) -> list[str]:
    route, job, backend = _find(docs, "HTTPRoute", ROUTE), _find(docs, "Job", JOB), _find(docs, "Deployment", "chepb-backend")
    if route is None or job is None or backend is None:
        return [f"缺 HTTPRoute/{ROUTE}、Job/{JOB} 或 Deployment/chepb-backend"]
    errs = []
    if _annotation(route, "hook") != "PostSync" or _wave(route) <= _wave(job):
        errs.append(f"HTTPRoute/{ROUTE} 必須是 PostSync hook，wave 在 Job/{JOB}（{_wave(job)}）之後，否則換版還沒確認就公布")
    if _annotation(route, "hook-delete-policy") != "BeforeHookCreation":
        errs.append(f"HTTPRoute/{ROUTE} 的 hook-delete-policy 只能是 BeforeHookCreation，否則公布完就被刪掉")
    want = {"type": "Exact", "value": RELEASE_PATH + str((backend["metadata"].get("labels") or {}).get(VERSION_LABEL))}
    rules = route["spec"].get("rules") or []
    got = [m.get("path") for r in rules for m in r.get("matches") or []]
    if got != [want]:
        errs.append(f"HTTPRoute/{ROUTE} 的路徑是 {got}，smoke test 等的是 {want}")
    names = [(f.get("extensionRef") or {}).get("name") for r in rules for f in r.get("filters") or []]
    snippets = [
        s.get("value", "").strip()
        for n in names
        for s in ((_find(docs, "SnippetsFilter", n) or {}).get("spec") or {}).get("snippets") or []
    ]
    if snippets != ["return 204;"]:
        errs.append(f"HTTPRoute/{ROUTE} 必須由 SnippetsFilter 回 204（現在是 {snippets}）")
    return errs


def selftest() -> int:
    def hook(kind: str, name: str, wave: str, policy: str, spec: Doc) -> Doc:
        ann = {"hook": "PostSync", "sync-wave": wave, "hook-delete-policy": policy}
        return {"kind": kind, "metadata": {"name": name, "annotations": {f"argocd.argoproj.io/{k}": v for k, v in ann.items()}}, "spec": spec}

    script = "for w in " + " ".join(sorted(MUST_VERIFY)) + "; do kubectl rollout status $w; done"
    verbs = ["get", "list", "watch"]
    good: list[Doc] = [
        hook("Job", JOB, "3", "BeforeHookCreation,HookSucceeded", {"template": {"spec": {"containers": [{"command": ["sh", "-c", script]}]}}}),
        {"kind": "Role", "metadata": {"name": JOB}, "rules": [
            {"resources": ["deployments"], "resourceNames": ["chepb-backend", "chepb-frontend"], "verbs": verbs},
            {"resources": ["statefulsets"], "resourceNames": ["chepb-keycloak"], "verbs": verbs},
        ]},
        {"kind": "Deployment", "metadata": {"name": "chepb-backend", "labels": {VERSION_LABEL: "v1.2.0"}}},
        {"kind": "Deployment", "metadata": {"name": "chepb-frontend"}},
        {"kind": "StatefulSet", "metadata": {"name": "chepb-keycloak"}},
        hook("HTTPRoute", ROUTE, "4", "BeforeHookCreation", {"rules": [{
            "matches": [{"path": {"type": "Exact", "value": "/-/release/v1.2.0"}}],
            "filters": [{"extensionRef": {"name": "release-204"}}],
        }]}),
        {"kind": "SnippetsFilter", "metadata": {"name": "release-204"}, "spec": {"snippets": [{"value": "return 204;\n"}]}},
    ]
    assert check_job(good) == [] and check_route(good) == [], (check_job(good), check_route(good))

    job, role, backend, _frontend, _keycloak, route, snippet = range(7)

    def broken(change: Any) -> list[str]:
        docs = copy.deepcopy(good)
        change(docs)
        return check_job(docs) + check_route(docs)

    def annotate(i: int, key: str, value: str) -> Any:
        return lambda d: d[i]["metadata"]["annotations"].update({f"argocd.argoproj.io/{key}": value})

    def path(**kw: str) -> Any:
        return lambda d: d[route]["spec"]["rules"][0]["matches"][0]["path"].update(kw)

    cases: dict[str, Any] = {
        "HTTPRoute 與 Job 同一個 wave": annotate(route, "sync-wave", "3"),
        "HTTPRoute 不是 PostSync": annotate(route, "hook", "Sync"),
        "公布完就刪": annotate(route, "hook-delete-policy", "BeforeHookCreation,HookSucceeded"),
        "Job 不是 PostSync": annotate(job, "hook", "Sync"),
        "路徑沒帶到版本": path(value="/-/release/VERSION"),
        "路徑是前綴比對": path(type="PathPrefix"),
        "版本標籤換了、路徑沒跟上": lambda d: d[backend]["metadata"]["labels"].update({VERSION_LABEL: "v1.3.0"}),
        "不是回 204": lambda d: d[snippet]["spec"]["snippets"][0].update(value="return 404;"),
        "Job 漏查 Keycloak": lambda d: d[job]["spec"]["template"]["spec"]["containers"][0].update(command=[script.replace("statefulset/chepb-keycloak", "")]),
        "Role 少給 watch": lambda d: d[role]["rules"][0].update(verbs=["get"]),
        "工作負載改名": lambda d: d[backend + 1]["metadata"].update(name="chepb-web"),
        "整個拿掉": lambda d: d.pop(route),
    }
    for name, change in cases.items():
        assert broken(change), f"selftest：「{name}」沒有被擋下"
    print(f"[{SCRIPT_NAME}] selftest OK")
    return 0


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    errs: list[str] = []
    for overlay in APP_OVERLAYS:
        docs = [d for d in kustomize_build(str(REPO_ROOT / overlay), allow_standalone_kustomize=True) if d]
        found = check_job(docs) + (check_route(docs) if overlay == PROD else [])
        errs.extend(f"{overlay}: {e}" for e in found)
    for e in errs:
        print(f"[{SCRIPT_NAME}] ERROR: {e}", file=sys.stderr)
    if not errs:
        print(f"[{SCRIPT_NAME}] OK")
    return 1 if errs else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
