#!/usr/bin/env python3
"""
check-workload-connection-labels.py
===================================
Close the blind spot that lets a workload ship without a
``postgres-access`` label: a pod whose init container runs an inline
``psycopg.connect(host="chepb-postgres-pooler-rw")`` but the pod carries no
``postgres-access`` label, so the ``allow-postgres-access-egress``
NetworkPolicy silently blocked the egress → connect hung with no output →
the PostSync hook Job stalled to its deadline → ArgoCD sync stuck forever.

Why the existing checks missed it
---------------------------------
``check-np-capability-labels.py`` validates *label ↔ NetworkPolicy*
consistency: its FORWARD rule says "if a pod is selected by an egress NP that
routes to service X, it must carry X-access". But a pod that *needs* X yet has
*neither* the label *nor* the egress route is invisible to that model — no
route means "no requirement". The pod's real intent lives in its **inline
script / literal env host**, not in the NP graph.

What this check enforces (INTENT invariant)
-------------------------------------------
For every workload (Deployment/StatefulSet/Job/CronJob), scan each container
and initContainer's ``command``/``args`` (inline scripts) and **literal** env
values for a backing-service host signature. Each detected connection REQUIRES
the matching capability label on the pod template.

Detection is deliberately limited to manifest-visible *literal* evidence
(inline-script hosts, ``psycopg.connect``/``redis://`` etc., literal
env values) plus one code-level signal: a container that runs
``python -m chepb.cli.<mod>`` whose module source directly calls ``init_redis()``
/ ``init_cache()`` (published by the app contract on the overlay's backend image label, see _app_contract.py) dials state / cache Valkey (連線意圖在程式碼裡、不在 manifest
字面——2026-10-12 warm CronJob 改用 state Valkey 卻沒貼 valkey-access，egress 被擋，
聽期迴圈空轉灌爆 Loki)。It does NOT infer from secret names or ``envFrom`` — those
are unreliable (a secret mounted but never dialed is a false
positive). Other code-level connections configured via secrets are out of scope here;
those are declared by the author via the label and verified by
``check-np-capability-labels.py``.

Usage:
  python3 ci/scripts/check-workload-connection-labels.py [overlay ...]
  Defaults to apps prod + staging overlays.

Exit 0: every literal connection has its capability label.
Exit 1: at least one workload connects to a capability service without the label.
Exit 2: script/kustomize error.

Dependencies: python3 (>=3.10), pyyaml, kubectl kustomize (or kustomize).
"""
from __future__ import annotations

import re
import sys

import _app_contract
import _cutover
from _np_manifest_lib import all_containers, literal_text
from _np_manifest_lib import kustomize_build as _kustomize_build
from _np_manifest_lib import pod_template

from _exemptions import AnnotationExemptions

# ---------------------------------------------------------------------------
# Capability label → connection signatures.
# Matched against inline scripts (command/args) and LITERAL env values only.
# A match REQUIRES a connection context — a driver call, a URL scheme, or a
# host:port — never a bare service name. (A bare name like a config value
# `cluster.name: chepb-embedding` is NOT a dialed connection and must not match.)
# DB services are identified by driver/scheme/port; HTTP services by an
# http(s):// URL to their host or a host:port literal.
# ---------------------------------------------------------------------------
SIGNATURES: list[tuple[str, re.Pattern[str]]] = [
    # psycopg/asyncpg drivers, postgresql:// scheme, the :5432 / ", 5432" port,
    # or a CNPG read/write pooler host.
    ("postgres-access", re.compile(
        r"psycopg\.|asyncpg\.|postgresql(?:\+\w+)?://|[\s,:]5432\b|-pooler-(?:rw|ro)\b",
        re.I)),
    ("valkey-access", re.compile(r"redis(?:s)?://|[\s,:]6379\b|[a-z0-9-]*-valkey:\d", re.I)),
    ("embedding-access", re.compile(r"https?://[a-z0-9.-]*chepb-embedding|chepb-embedding:\d", re.I)),
    ("seaweedfs-access", re.compile(r"https?://[a-z0-9.-]*-seaweedfs|[a-z0-9-]*-seaweedfs:\d", re.I)),
    ("litellm-access", re.compile(r"https?://[a-z0-9.-]*litellm-proxy|litellm-proxy:\d", re.I)),
]

# chepb-valkey-cache／staging-valkey-cache 的主機字串同時含 `redis://` 與 `:6379`——
# 兩者都在 SIGNATURES 的 valkey-access 規則裡，會讓只接 cache 的 workload 被誤判成
# 也需要 valkey-access。required_caps() 先用這條找出 cache 連線並記下
# valkey-cache-access，再把命中的整段（含前面的 `redis://user@` scheme，若存在）從
# 文字裡挖掉才跑 SIGNATURES；只挖 host 而留下 scheme 沒有用——`redis://` 本身就是
# valkey-access 的獨立命中條件，不看後面接哪個 host。
CACHE_HOST_RX = re.compile(r"(?:redis(?:s)?://\S*?@)?[a-z0-9.$(){}_-]*-valkey-cache\S*", re.I)

# CLI 入口直接呼叫的連線初始化 → 需要的能力標籤：由應用側契約發布（映像 label 契約的
# backend.cli_connection_caps，generate_deploy_contract.py 從 chepb/cli/*.py 推導）。這裡不讀應用原始碼。
CLI_MODULE_RX = re.compile(r"-m\s+chepb\.cli\.(\w+)")


def cli_init_caps(text: str, table: dict[str, list[str]]) -> dict[str, str]:
    """``python -m chepb.cli.<mod>`` 的入口模組直接 init 了哪些 Valkey 池 → 能力標籤。"""
    found: dict[str, str] = {}
    for mod in CLI_MODULE_RX.findall(text):
        for cap in table.get(mod, []):
            found.setdefault(cap, f"chepb.cli.{mod}（契約：直接 init 連線池）")
    return found


# Opt-out: a workload may set this annotation to skip a specific capability when
# the literal match is a genuine false positive (documented host string that is
# never dialed). Value = comma-separated capability labels.
SKIP_ANNOTATION = "chepb.dev/connection-labels-skip"

# 未使用的 skip 也算違規（RUF100 語意，見 _exemptions.py）：workload 早就不再
# 字面連那個服務了、annotation 還留著，只會讓人以為它仍需要豁免。
SKIP = AnnotationExemptions("check-workload-connection-labels", SKIP_ANNOTATION)


def required_caps(tmpl: dict, cli_caps: dict[str, list[str]]) -> dict[str, str]:
    """Map required capability label → the matched evidence snippet."""
    found: dict[str, str] = {}
    for c in all_containers(tmpl):
        text = literal_text(c)
        if not text:
            continue
        cache_match = CACHE_HOST_RX.search(text)
        if cache_match and "valkey-cache-access" not in found:
            found["valkey-cache-access"] = f"{c.get('name', '?')}: …{cache_match.group(0)}…"
        for cap, evidence in cli_init_caps(text, cli_caps).items():
            found.setdefault(cap, evidence)
        text = CACHE_HOST_RX.sub(" ", text)
        for cap, rx in SIGNATURES:
            if cap in found:
                continue
            m = rx.search(text)
            if m:
                found[cap] = f"{c.get('name', '?')}: …{m.group(0)}…"
    return found


def kustomize_build(overlay: str) -> list[dict]:
    return _kustomize_build(overlay, allow_standalone_kustomize=True)


# Apps overlays only: the SIGNATURES table above is written against this repo's
# own backing services, none of which the infrastructure overlays dial.
DEFAULT_OVERLAYS = list(_app_contract.CONTRACT_OVERLAYS)


def check_overlay(overlay: str) -> list[str]:
    violations: list[str] = []
    _image, contract = _app_contract.load(overlay)
    cli_caps = contract["backend"]["cli_connection_caps"]
    for doc in kustomize_build(overlay):
        tmpl = pod_template(doc)
        if tmpl is None:
            continue
        meta = tmpl.get("metadata") or {}
        labels = meta.get("labels") or {}
        name = doc.get("metadata", {}).get("name", "?")
        kind = doc.get("kind", "?")
        skip = {
            s.strip()
            for s in (meta.get("annotations") or {}).get(SKIP_ANNOTATION, "").split(",")
            if s.strip()
        }
        SKIP.declared(f"{kind}/{name}", skip)
        for cap, evidence in required_caps(tmpl, cli_caps).items():
            if labels.get(cap) != "true":
                # 先判違規、再問豁免：反過來的話，一個本來就不違規的 workload 也會
                # 讓它的 annotation 看起來有用，未使用偵測就永遠不會觸發。
                if SKIP.allows(f"{kind}/{name}", cap):
                    continue
                violations.append(
                    f"  {kind}/{name}: dials {cap.removesuffix('-access')} "
                    f"({evidence}) but pod template lacks label '{cap}: \"true\"'"
                )
    return violations


def _selftest() -> int:
    """Guard the signature regexes — the false-positive boundary breaks silently."""
    def caps(*containers):
        return set(required_caps({"spec": {"containers": list(containers)}}, cli_caps={}))

    # postgres via psycopg driver → detected
    assert caps({"name": "c", "command": ["python", "-c", "psycopg.connect(host='x-pooler-rw')"]}) == {"postgres-access"}, "psycopg not detected"
    # postgres via port literal (socket probe form: host, port = 'chepb-postgres', 5432)
    assert "postgres-access" in caps({"name": "c", "command": ["sh", "-c", 'h="chepb-postgres", 5432']}), "5432 port not detected"
    # embedding via http URL → detected
    assert caps({"name": "c", "env": [{"name": "U", "value": "http://chepb-embedding"}]}) == {"embedding-access"}, "embedding url not detected"
    # FALSE-POSITIVE GUARD: bare service name (a config value, not a dialed connection) must NOT match
    assert caps({"name": "c", "env": [{"name": "cluster.name", "value": "chepb-embedding"}]}) == set(), "bare name false-positive"
    # secret-injected env (valueFrom) is not literal → must NOT match
    assert caps({"name": "c", "env": [{"name": "DATABASE_URL", "valueFrom": {"secretKeyRef": {"name": "x", "key": "uri"}}}]}) == set(), "valueFrom should be ignored"
    # cache host 同時含 redis:// 與 :6379，兩者都在 valkey-access 規則裡——沒有先挖掉
    # cache 的 host 字串，只接 cache 的 workload 會被誤判也需要 valkey-access。
    assert caps({"name": "c", "env": [{"name": "U", "value": "redis://:$(P)@chepb-valkey-cache:6379/0"}]}) == {
        "valkey-cache-access"
    }, "cache host must not also trip generic valkey-access"
    # 同一個 container 兩個都連：一般 valkey 與 cache 的 host 字串不重疊，兩個能力都要收到。
    assert caps({"name": "c", "env": [{"name": "U", "value": "chepb-valkey:6379 chepb-valkey-cache:6379"}]}) == {
        "valkey-access",
        "valkey-cache-access",
    }, "connecting to both must require both labels"
    # CLI 入口直接 init 連線池（由契約發布）→ 對應能力，manifest 沒有任何字面連線也要抓到。
    table = {"run_x": ["valkey-access", "valkey-cache-access"], "run_y": ["valkey-cache-access"]}
    cmd = lambda mod: "\n".join(["python", "-m", f"chepb.cli.{mod}"])  # noqa: E731
    assert set(cli_init_caps(cmd("run_x"), table)) == {"valkey-access", "valkey-cache-access"}, "cli init_redis/init_cache"
    assert set(cli_init_caps(cmd("run_y"), table)) == {"valkey-cache-access"}, "cli init_cache only"
    assert set(cli_init_caps(cmd("run_missing"), table)) == set(), "module without connections must be ignored"
    assert set(cli_init_caps("python -c print(1)", table)) == set(), "non-cli command"
    print("selftest OK")
    return 0


def main() -> int:
    if "--selftest" in sys.argv[1:]:
        return _selftest()
    overlays = sys.argv[1:] or DEFAULT_OVERLAYS
    all_violations: list[str] = []
    contract_missing = False
    checked = 0
    for overlay in overlays:
        print(f"Checking workload connection labels in {overlay} ...")
        try:
            # 切換期間（_cutover.py）：backend 映像還在舊 registry 的 overlay（prod）明示略過，其餘照驗。
            skip = _cutover.legacy_registry_skip(overlay)
            if skip:
                _cutover.warn("check-workload-connection-labels", skip)
                continue
            v = check_overlay(overlay)
        except _app_contract.ContractError as exc:
            print(f"ERROR: {overlay}: {exc}")
            contract_missing = True
            continue
        checked += 1
        if v:
            for line in v:
                print(line)
        else:
            print("  ✓ all literal connections carry their capability label")
        all_violations.extend(v)

    print()
    if contract_missing:
        print("FAIL: 取不到 overlay 所引用映像的應用契約，CLI 入口的連線能力無從判斷。")
        return 1
    if not checked:
        print("FAIL: 沒有任何 overlay 實際被檢查（全被略過等於沒有在驗）。")
        return 1
    if all_violations:
        print(f"FAIL: {len(all_violations)} workload(s) dial a capability service "
              "without the matching access label.")
        print("Add the label to the pod template (it grants the egress NetworkPolicy "
              "route); without it the service's egress NP silently blocks the connection "
              "and the workload hangs.")
        return 1
    print("OK: workload connection-label intent check passed.")
    return SKIP.report()


if __name__ == "__main__":
    sys.exit(main())
