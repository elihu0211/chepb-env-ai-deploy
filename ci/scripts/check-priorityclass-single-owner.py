#!/usr/bin/env python3
"""Fail if the same PriorityClass name is declared in more than one Git path.

Argo tracks cluster-scoped PriorityClasses per Application. Duplicate manifests
in chepb-ci + chepb-apps-* cause SharedResourceWarning and permanent OutOfSync
(2026-07-25: PriorityClass/chepb-ci).
"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

import yaml

ROOT_MARKERS = ("infra/k8s/apps", "infra/k8s/infrastructure")
SKIP_PARTS = ("sealed-secrets/chart", "/charts/", "node_modules")


def main() -> int:
    repo = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    by_name: dict[str, list[str]] = defaultdict(list)
    for base in ROOT_MARKERS:
        root = repo / base
        if not root.is_dir():
            continue
        for path in root.rglob("*.yaml"):
            rel = str(path.relative_to(repo))
            if any(s in rel for s in SKIP_PARTS):
                continue
            try:
                text = path.read_text()
            except OSError:
                continue
            if "kind: PriorityClass" not in text:
                continue
            for doc in yaml.safe_load_all(text):
                if not isinstance(doc, dict):
                    continue
                if doc.get("kind") != "PriorityClass":
                    continue
                name = (doc.get("metadata") or {}).get("name")
                if name:
                    by_name[name].append(rel)

    rc = 0
    for name, paths in sorted(by_name.items()):
        uniq = sorted(set(paths))
        print(f"PriorityClass/{name}: {len(uniq)} declaration(s) → {', '.join(uniq)}")
        if len(uniq) > 1:
            print(
                f"ERROR: PriorityClass/{name} owned by multiple paths — "
                "pick one Argo Application owner to avoid SharedResourceWarning/OutOfSync",
                file=sys.stderr,
            )
            rc = 1
    if rc == 0:
        print("OK: each PriorityClass has a single Git declaration")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
