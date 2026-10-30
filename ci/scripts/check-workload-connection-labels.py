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
/ ``init_cache()`` dials state / cache Valkey (連線意圖在程式碼裡、不在 manifest
字面——2026-10-12 warm CronJob 改用 state Valkey 卻沒貼 valkey-access，egress 被擋，
聽期迴圈空轉灌爆 Loki)。It does NOT infer from secret names or ``envFrom`` — those
are unreliable (a secret mounted but never dialed is a false
positive). Other code-level connections configured via secrets are out of scope here;
those are declared by the author via the label and verified by
``check-np-capability-labels.py``.

Usage:
  python3 infra/ci/scripts/check-workload-connection-labels.py [overlay ...]
  Defaults to apps prod + staging overlays.

Exit 0: every literal connection has its capability label.
Exit 1: at least one workload connects to a capability service without the label.
Exit 2: script/kustomize error.

Dependencies: python3 (>=3.10), pyyaml, kubectl kustomize (or kustomize).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from _np_manifest_lib import APP_OVERLAYS, all_containers, literal_text
from _np_manifest_lib import kustomize_build as _kustomize_build
from _np_manifest_lib import pod_template
from _paths import REPO_ROOT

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

# CLI 入口直接呼叫的連線初始化 → 需要的能力標籤。只看入口模組本身的直接呼叫，
# 不追 import：追得越深越容易把「只在別的路徑才用到」的連線誤判成必須。
CLI_MODULE_RX = re.compile(r"-m\s+(chepb\.cli\.\w+)")
CLI_INIT_CAPS: list[tuple[str, re.Pattern[str]]] = [
    ("valkey-access", re.compile(r"\binit_redis\s*\(")),
    ("valkey-cache-access", re.compile(r"\binit_cache\s*\(")),
]
CLI_SRC_DIR = REPO_ROOT / "backend" / "src" / "chepb" / "cli"


def cli_init_caps(text: str, src_dir: Path = CLI_SRC_DIR) -> dict[str, str]:
    """``python -m chepb.cli.<mod>`` 的入口模組直接 init 了哪些 Valkey 池 → 能力標籤。"""
    found: dict[str, str] = {}
    for mod in CLI_MODULE_RX.findall(text):
        src = src_dir / f"{mod.rsplit('.', 1)[-1]}.py"
        if not src.is_file():
            continue
        code = src.read_text(encoding="utf-8")
        for cap, rx in CLI_INIT_CAPS:
            m = rx.search(code)
            if m and cap not in found:
                found[cap] = f"{mod}: {m.group(0)})"
    return found


# Opt-out: a workload may set this annotation to skip a specific capability when
# the literal match is a genuine false positive (documented host string that is
# never dialed). Value = comma-separated capability labels.
SKIP_ANNOTATION = "chepb.dev/connection-labels-skip"

# 未使用的 skip 也算違規（RUF100 語意，見 _exemptions.py）：workload 早就不再
# 字面連那個服務了、annotation 還留著，只會讓人以為它仍需要豁免。
SKIP = AnnotationExemptions("check-workload-connection-labels", SKIP_ANNOTATION)


def required_caps(tmpl: dict) -> dict[str, str]:
    """Map required capability label → the matched evidence snippet."""
    found: dict[str, str] = {}
    for c in all_containers(tmpl):
        text = literal_text(c)
        if not text:
            continue
        cache_match = CACHE_HOST_RX.search(text)
        if cache_match and "valkey-cache-access" not in found:
            found["valkey-cache-access"] = f"{c.get('name', '?')}: …{cache_match.group(0)}…"
        for cap, evidence in cli_init_caps(text).items():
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
DEFAULT_OVERLAYS = list(APP_OVERLAYS)


def check_overlay(overlay: str) -> list[str]:
    violations: list[str] = []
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
        for cap, evidence in required_caps(tmpl).items():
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
        return set(required_caps({"spec": {"containers": list(containers)}}))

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
    # CLI 入口程式碼直接 init_redis()/init_cache() → 對應能力，manifest 沒有任何字面連線也要抓到。
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "run_x.py").write_text("async def run_once():\n    await init_redis()\n    await init_cache()\n")
        (Path(d) / "run_y.py").write_text("async def run_once():\n    await init_cache()\n")
        cmd = lambda mod: "\n".join(["python", "-m", f"chepb.cli.{mod}"])  # noqa: E731
        assert set(cli_init_caps(cmd("run_x"), Path(d))) == {"valkey-access", "valkey-cache-access"}, "cli init_redis/init_cache"
        assert set(cli_init_caps(cmd("run_y"), Path(d))) == {"valkey-cache-access"}, "cli init_cache only"
        assert set(cli_init_caps(cmd("run_missing"), Path(d))) == set(), "missing module must be ignored"
        assert set(cli_init_caps("python -c print(1)", Path(d))) == set(), "non-cli command"
    print("selftest OK")
    return 0


def main() -> int:
    if "--selftest" in sys.argv[1:]:
        return _selftest()
    overlays = sys.argv[1:] or DEFAULT_OVERLAYS
    all_violations: list[str] = []
    for overlay in overlays:
        print(f"Checking workload connection labels in {overlay} ...")
        v = check_overlay(overlay)
        if v:
            for line in v:
                print(line)
        else:
            print("  ✓ all literal connections carry their capability label")
        all_violations.extend(v)

    print()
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
