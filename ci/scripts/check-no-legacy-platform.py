#!/usr/bin/env python3
"""repo 內不得再出現舊託管平台與自架 CI 執行主機的字樣：追蹤的檔案內容與路徑都查，註解與文件也算。

為什麼：本庫已遷到 GitHub，CI 只跑 GitHub-hosted。殘留的舊 URL、舊 registry 路徑、舊 CI 指令或已退場的自架執行主機說明，
輕則讓人照著做出錯，重則讓叢集設定指回已不維護的來源。這支守門不讓它們再長回來。

字樣用 "git" "lab"、"run" "ner" 拼接寫成，本檔自己才不會命中。

結束碼：0 乾淨；1 有命中。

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
_HOST = "run" "ner"
PATTERN = re.compile(
    "|".join([_OLD, "g" "lab", f"自架.{{0,8}}{_HOST}", f"self-?hosted[ -]{_HOST}"]),
    re.IGNORECASE,
)


def hits(path: str, text: str) -> list[str]:
    """路徑與內容的命中，格式「path:行號: 內容」（路徑命中行號為 0）。"""
    found = [f"{path}:0: （檔名）"] if PATTERN.search(path) else []
    for lineno, line in enumerate(text.splitlines(), 1):
        if PATTERN.search(line):
            found.append(f"{path}:{lineno}: {line.strip()[:120]}")
    return found


def check(files: dict[str, str]) -> list[str]:
    problems: list[str] = []
    for path, text in sorted(files.items()):
        problems.extend(hits(path, text))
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
    assert check(clean) == []
    assert check({**clean, "d.md": f"see {word.upper()}.com\n"}) == [f"d.md:1: see {word.upper()}.com"]
    assert check({**clean, f"{word}-ci.yml": ""}) == [f"{word}-ci.yml:0: （檔名）"], "檔名也要查"
    assert check({**clean, "g.sh": "g" "lab auth login\n"}) == ["g.sh:1: g" "lab auth login"]
    assert check({**clean, "global.md": "globally unique\n"}) == [], "global 不是舊平台，不能誤報"
    assert check({**clean, "h.md": f"自架 CI {_HOST}\n"}) == [f"h.md:1: 自架 CI {_HOST}"]
    assert check({**clean, "i.md": f"Self-Hosted {_HOST}\n"}) == [f"i.md:1: Self-Hosted {_HOST}"]
    assert check({**clean, "j.md": f"CI {_HOST}（GitHub-hosted）\n"}) == [], "GitHub-hosted 不是自架，不能誤報"
    assert check({**clean, "k.md": "自架底圖、self-hosted Langfuse\n"}) == [], "自架的服務不是自架執行主機，不能誤報"
    print(f"{SCRIPT_NAME} selftest OK")
    return 0


def main() -> int:
    problems = check(tracked_files())
    for line in problems:
        print(f"[{SCRIPT_NAME}] ERROR: {line}", file=sys.stderr)
    if problems:
        print(f"[{SCRIPT_NAME}] 共 {len(problems)} 項：repo 內不得再出現舊託管平台或自架 CI 執行主機的字樣（說明見本檔開頭）。", file=sys.stderr)
        return 1
    print(f"[{SCRIPT_NAME}] OK：追蹤的檔案沒有舊託管平台與自架 CI 執行主機的字樣。")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else main())
