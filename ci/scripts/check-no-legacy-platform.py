#!/usr/bin/env python3
"""repo 內不得再出現舊託管平台的字樣：追蹤的檔案內容與路徑都查，註解與文件也算。

為什麼：本庫已遷到 GitHub。殘留的舊 URL、舊 registry 路徑或舊 CI 指令，輕則讓人照著做出錯，重則讓叢集設定指回
已不維護的來源。這支守門不讓它們再長回來。

字樣用 "git" "lab" 拼接寫成，本檔自己才不會命中。

切換日前仍待處理的檔案列在 PENDING_CUTOVER：它們屬於只有切換日才能生效的變更（Argo CD 讀的倉庫網址、映像路徑），
由 cutover PR 修改。列在這裡的檔案若已不含字樣，守門會要求把它移除，所以清單只會縮短；切換完成後應為空。

結束碼：0 乾淨；1 有命中（或 PENDING_CUTOVER 有過期項目）。

Usage:
  python3 ci/scripts/check-no-legacy-platform.py
  python3 ci/scripts/check-no-legacy-platform.py --selftest
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _paths import REPO_ROOT

SCRIPT_NAME = "check-no-legacy-platform"
_OLD = "git" "lab"
PATTERN = re.compile(f"{_OLD}|g" "lab", re.IGNORECASE)

PENDING_CUTOVER: tuple[str, ...] = (
    # cutover/github-repo：Argo CD 讀本庫的網址與憑證
    "ci/scripts/check-argocd-source-repos.py",
    "clusters/README.md",
    "clusters/prod/git-source.yaml",
    f"clusters/prod/{_OLD}-chepb-repo-sealedsecret.yaml",
    "clusters/prod/kustomization.yaml",
    "clusters/staging/git-source.yaml",
    f"clusters/staging/{_OLD}-chepb-repo-sealedsecret.yaml",
    "clusters/staging/kustomization.yaml",
    "docs/argocd-repository.md",
    # cutover/github-registry：映像路徑與拉取憑證
    "apps/base/kustomization.yaml",
    "apps/base/stale-job-reaper/cronjob.yaml",
    "apps/overlays/prod/kustomization.yaml",
    "apps/overlays/prod/sealed-secrets/chepb-registry-secret.yaml",
    "apps/overlays/staging/kustomization.yaml",
    "apps/overlays/staging/sealed-secrets/chepb-registry-secret.yaml",
    "clusters/staging/image-updater.yaml",
    "renovate.jsonc",
    "scripts/ops/run-force-sync-moj.sh",
    "scripts/ops/run-rename-kb-escaped-documents.sh",
)


def hits(path: str, text: str) -> list[str]:
    """路徑與內容的命中，格式「path:行號: 內容」（路徑命中行號為 0）。"""
    found = [f"{path}:0: （檔名）"] if PATTERN.search(path) else []
    for lineno, line in enumerate(text.splitlines(), 1):
        if PATTERN.search(line):
            found.append(f"{path}:{lineno}: {line.strip()[:120]}")
    return found


def check(files: dict[str, str], pending: tuple[str, ...]) -> list[str]:
    problems: list[str] = []
    for path, text in sorted(files.items()):
        if path not in pending:
            problems.extend(hits(path, text))
    for path in pending:
        if path not in files or not hits(path, files[path]):
            problems.append(f"{path}: 已不含舊託管平台字樣（或檔案不存在），請從 PENDING_CUTOVER 移除")
    return problems


def tracked_files() -> dict[str, str]:
    names = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True, cwd=REPO_ROOT).stdout.split(b"\0")
    files: dict[str, str] = {}
    for raw in filter(None, names):
        name = raw.decode()
        data = (REPO_ROOT / name).read_bytes() if (REPO_ROOT / name).is_file() else b""
        files[name] = "" if b"\0" in data else data.decode("utf-8", errors="ignore")
    return files


def _selftest() -> int:
    word = _OLD
    clean = {"a.md": "沒有舊平台\n", "b/c.yaml": "image: ghcr.io/x/y\n"}
    assert check(clean, ()) == []
    assert check({**clean, "d.md": f"see {word.upper()}.com\n"}, ()) == [f"d.md:1: see {word.upper()}.com"]
    assert check({**clean, f"{word}-ci.yml": ""}, ()) == [f"{word}-ci.yml:0: （檔名）"], "檔名也要查"
    assert check({**clean, "g.sh": "g" "lab auth login\n"}, ()) == ["g.sh:1: g" "lab auth login"]
    assert check({**clean, "global.md": "globally unique\n"}, ()) == [], "global 不是舊平台，不能誤報"
    # 待切換的檔案：命中不報；已乾淨或不存在就要求移除
    pending = {**clean, "p.yaml": f"url: {word}.com/x\n"}
    assert check(pending, ("p.yaml",)) == []
    stale = check(clean, ("a.md",))
    assert len(stale) == 1 and "PENDING_CUTOVER" in stale[0], stale
    assert len(check(clean, ("missing.md",))) == 1
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


def main() -> int:
    problems = check(tracked_files(), PENDING_CUTOVER)
    for line in problems:
        print(f"[{SCRIPT_NAME}] ERROR: {line}", file=sys.stderr)
    if problems:
        print(f"[{SCRIPT_NAME}] 共 {len(problems)} 項：repo 內不得再出現舊託管平台的字樣（說明見本檔開頭）。", file=sys.stderr)
        return 1
    print(f"[{SCRIPT_NAME}] OK：追蹤的檔案沒有舊託管平台的字樣。")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
