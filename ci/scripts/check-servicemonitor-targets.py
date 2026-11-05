#!/usr/bin/env python3
"""
check-servicemonitor-targets.py

ServiceMonitor 的 selector 比不到任何 Service，或 endpoint 的 port 名稱不在被比到的 Service 上時，
Prometheus Operator 不報錯、不產生事件：targets 就是 0，指標默默沒有。連 `up == 0` 類告警也不會響，
因為沒有目標就沒有 `up` 序列——失敗只表現成「什麼都沒有」。最常踩的雷：selector 比對的是 Service 自己的
`metadata.labels`，不是 `spec.selector`（那是選 pod 用的），見 infrastructure/base/datastores/services.yaml
chepb-valkey 的註解。

驗的是渲染結果，不讀應用原始碼。每區（staging／prod）把 apps 與 infrastructure 兩個 overlay 的渲染合併後再比對
（ServiceMonitor 與它的 Service 可能分屬兩層），對每個 ServiceMonitor：

1. selector（matchLabels／matchExpressions）在 namespaceSelector 範圍內（沒寫＝ServiceMonitor 自己的
   namespace）至少比到一個 Service 的 metadata.labels。
2. 每個寫 `port:` 的 endpoint，該名稱要出現在至少一個被比到的 Service 的 ports。只寫 `targetPort:` 的
   endpoint 不驗。
3. 每區至少要渲染出一個 ServiceMonitor：渲染結果裡一個都沒有，守門變成恆真，比沒有守門更糟。

不驗 PodMonitor：CNPG Pooler 的 pod 由 operator 產生，不在渲染結果裡，無從比對。

Usage:
  python3 ci/scripts/check-servicemonitor-targets.py
  python3 ci/scripts/check-servicemonitor-targets.py --selftest
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from _np_manifest_lib import APP_OVERLAYS, INFRA_OVERLAYS, kustomize_build

SCRIPT_NAME = "check-servicemonitor-targets"


def _ns(doc: dict[str, Any]) -> str:
    return (doc.get("metadata") or {}).get("namespace") or ""


def selector_matches(selector: dict[str, Any] | None, labels: dict[str, str]) -> bool:
    """Kubernetes LabelSelector 語意；空 selector 比到全部，未知 operator 一律不比到。"""
    sel = selector or {}
    for key, value in (sel.get("matchLabels") or {}).items():
        if labels.get(key) != value:
            return False
    for expr in sel.get("matchExpressions") or []:
        key, op, values = expr.get("key"), expr.get("operator"), expr.get("values") or []
        if op == "In":
            ok = key in labels and labels[key] in values
        elif op == "NotIn":
            ok = key not in labels or labels[key] not in values
        elif op == "Exists":
            ok = key in labels
        elif op == "DoesNotExist":
            ok = key not in labels
        else:
            ok = False
        if not ok:
            return False
    return True


def _in_scope(sm: dict[str, Any], service: dict[str, Any]) -> bool:
    nsel = (sm.get("spec") or {}).get("namespaceSelector") or {}
    if nsel.get("any"):
        return True
    if nsel.get("matchNames"):
        return _ns(service) in set(nsel["matchNames"])
    return _ns(service) == _ns(sm)


def servicemonitor_violations(docs: list[dict[str, Any]]) -> list[str]:
    services = [d for d in docs if d.get("kind") == "Service"]
    errs: list[str] = []
    for sm in (d for d in docs if d.get("kind") == "ServiceMonitor"):
        spec = sm.get("spec") or {}
        who = f"ServiceMonitor {_ns(sm)}/{(sm.get('metadata') or {}).get('name')}"
        matched = [
            s
            for s in services
            if _in_scope(sm, s) and selector_matches(spec.get("selector"), (s.get("metadata") or {}).get("labels") or {})
        ]
        if not matched:
            errs.append(
                f"{who} 的 selector 沒有比到任何 Service（targets 會是 0）。selector 比對的是 Service 的 "
                "metadata.labels，不是 spec.selector；也檢查 namespaceSelector"
            )
            continue
        ports = {p.get("name") for s in matched for p in (s.get("spec") or {}).get("ports") or [] if p.get("name")}
        for endpoint in spec.get("endpoints") or []:
            port = endpoint.get("port")
            if port and port not in ports:
                errs.append(f"{who} 的 endpoint port {port!r} 不在被比到的 Service 的 ports {sorted(ports)} 裡（該 endpoint 抓不到目標）")
    return errs


def _envs() -> dict[str, list[str]]:
    envs: dict[str, list[str]] = {}
    for overlay in [*APP_OVERLAYS, *INFRA_OVERLAYS]:
        envs.setdefault(Path(overlay).name, []).append(overlay)
    return envs


def main() -> int:
    errs: list[tuple[str, str]] = []
    counts: dict[str, int] = {}
    for env, overlays in sorted(_envs().items()):
        docs = [d for overlay in overlays for d in kustomize_build(overlay)]
        counts[env] = sum(1 for d in docs if d.get("kind") == "ServiceMonitor")
        if counts[env] == 0:
            errs.append((env, "渲染結果沒有任何 ServiceMonitor（守門會空轉）"))
        errs += [(env, e) for e in servicemonitor_violations(docs)]
    for env, e in errs:
        print(f"[{SCRIPT_NAME}] ERROR: {env}: {e}", file=sys.stderr)
    if not errs:
        detail = "、".join(f"{env} {n}" for env, n in sorted(counts.items()))
        print(f"[{SCRIPT_NAME}] ✓ 每個 ServiceMonitor 的 selector 與 endpoint port 都比得到 Service（{detail}）")
    return 1 if errs else 0


def _selftest() -> int:
    def svc(labels: dict[str, str], ports: list[str], ns: str = "chepb", spec_selector: dict[str, str] | None = None) -> dict[str, Any]:
        return {
            "kind": "Service",
            "metadata": {"name": "s", "namespace": ns, "labels": labels},
            "spec": {"ports": [{"name": p, "port": 1} for p in ports], "selector": spec_selector or {}},
        }

    def sm(selector: dict[str, Any], endpoints: list[dict[str, Any]] | None = None, ns: str = "chepb", nsel: dict[str, Any] | None = None) -> dict[str, Any]:
        spec: dict[str, Any] = {"selector": selector, "endpoints": [{"port": "metrics"}] if endpoints is None else endpoints}
        if nsel is not None:
            spec["namespaceSelector"] = nsel
        return {"kind": "ServiceMonitor", "metadata": {"name": "m", "namespace": ns}, "spec": spec}

    ok_svc = svc({"app": "x"}, ["metrics"])
    by_label = {"matchLabels": {"app": "x"}}
    assert servicemonitor_violations([ok_svc, sm(by_label)]) == []
    assert servicemonitor_violations([sm(by_label)]), "沒有任何 Service 必須擋"
    # 真正踩過的雷：label 只寫在 spec.selector，Service 自己的 metadata.labels 是空的。
    assert servicemonitor_violations([svc({}, ["metrics"], spec_selector={"app": "x"}), sm(by_label)]), "label 只在 spec.selector 必須擋"
    assert servicemonitor_violations([svc({"app": "x"}, ["http"]), sm(by_label)]), "port 名稱對不上必須擋"
    assert servicemonitor_violations([ok_svc, sm(by_label, endpoints=[{"port": "metrics"}, {"port": "typo"}])]), "多個 endpoint 其中一個壞必須擋"
    assert servicemonitor_violations([svc({"app": "x"}, ["http"]), sm(by_label, endpoints=[{"targetPort": 8080}])]) == [], "只寫 targetPort 不驗名稱"

    in_x = {"matchExpressions": [{"key": "app", "operator": "In", "values": ["a", "x"]}]}
    assert servicemonitor_violations([ok_svc, sm(in_x)]) == []
    assert servicemonitor_violations([svc({"app": "z"}, ["metrics"]), sm(in_x)]), "In 不含該值必須擋"
    assert servicemonitor_violations([svc({"app": "x"}, ["metrics"]), sm({"matchExpressions": [{"key": "app", "operator": "NotIn", "values": ["x"]}]})])
    assert servicemonitor_violations([svc({}, ["metrics"]), sm({"matchExpressions": [{"key": "app", "operator": "NotIn", "values": ["x"]}]})]) == []
    assert servicemonitor_violations([ok_svc, sm({"matchExpressions": [{"key": "app", "operator": "Exists"}]})]) == []
    assert servicemonitor_violations([svc({}, ["metrics"]), sm({"matchExpressions": [{"key": "app", "operator": "Exists"}]})])
    assert servicemonitor_violations([svc({}, ["metrics"]), sm({"matchExpressions": [{"key": "app", "operator": "DoesNotExist"}]})]) == []
    assert servicemonitor_violations([ok_svc, sm({"matchExpressions": [{"key": "app", "operator": "Bogus"}]})]), "未知 operator 不得當成比到"
    assert servicemonitor_violations([ok_svc, sm({})]) == [], "空 selector 比到全部"

    other_ns = svc({"app": "x"}, ["metrics"], ns="elsewhere")
    assert servicemonitor_violations([other_ns, sm(by_label)]), "沒寫 namespaceSelector 只看 ServiceMonitor 自己的 namespace"
    assert servicemonitor_violations([other_ns, sm(by_label, nsel={"matchNames": ["elsewhere"]})]) == []
    assert servicemonitor_violations([other_ns, sm(by_label, nsel={"matchNames": ["nope"]})])
    assert servicemonitor_violations([other_ns, sm(by_label, nsel={"any": True})]) == []
    assert servicemonitor_violations([ok_svc]) == [], "沒有 ServiceMonitor 本身不是這個函式的違規（恆真由 main 擋）"
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
