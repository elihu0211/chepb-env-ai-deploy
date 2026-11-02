#!/usr/bin/env python3
"""
Every SealedSecret encryptedData value must be a real kubeseal output.

sealed-secrets controller base64-decodes each encryptedData value before
decrypting it. A placeholder (or any non-base64 string) makes the whole
SealedSecret stop at `Synced=False: illegal base64 data at input byte N`,
which ArgoCD surfaces as Degraded on the owning Application — and, through
app-of-apps aggregation, on chepb-root. A field waiting for a human to seal
a credential must be *absent*, not a placeholder: leave `encryptedData` empty
and document the sealing steps in a comment.

三道檢查，都對真實 kubeseal 輸出零誤報：
  1. 是合法標準 base64（佔位字串幾乎必然不是）
  2. 不含明顯的佔位語彙（REPLACE / CHANGEME / TODO …）
  3. 長度不低於 _MIN_LEN——補掉「把佔位字串先 base64 編碼」這個繞過路徑。
     門檻依本 repo 實測設定：現有 145 個真實密封值最短 712 字元、
     第 5 百分位 716，沒有任何一個低於 300。
"""

import base64
import glob
import os
import re
import sys

import yaml

_PLACEHOLDER = re.compile(r"REPLACE|PLACEHOLDER|CHANGE[_-]?ME|TODO|XXXX|FIXME|<.*>", re.I)

#: kubeseal 的密文帶 RSA-OAEP 封裝的 session key，長度有結構性下限。取 256 是
#: 實測最短值（712）的三分之一多一點，餘裕足夠吸收未來換金鑰長度或 scope 的變動。
_MIN_LEN = 256


def _iter_sealed_secrets(repo_root: str):
    pattern = os.path.join(repo_root, "infra", "k8s", "**", "*.yaml")
    for path in glob.glob(pattern, recursive=True):
        try:
            with open(path, encoding="utf-8") as fh:
                docs = list(yaml.safe_load_all(fh))
        except (yaml.YAMLError, UnicodeDecodeError):
            continue
        for doc in docs:
            if isinstance(doc, dict) and doc.get("kind") == "SealedSecret":
                yield path, doc


def main() -> int:
    repo_root = sys.argv[1] if len(sys.argv) > 1 else "."
    violations: list[str] = []
    checked = 0

    for path, doc in _iter_sealed_secrets(repo_root):
        rel = os.path.relpath(path, repo_root)
        name = (doc.get("metadata") or {}).get("name", "<unnamed>")
        for key, value in ((doc.get("spec") or {}).get("encryptedData") or {}).items():
            checked += 1
            if not isinstance(value, str):
                violations.append(f"{rel} :: {name}.{key} — 值不是字串")
                continue
            if _PLACEHOLDER.search(value):
                violations.append(f"{rel} :: {name}.{key} — 看起來是佔位字串（{value[:24]!r}）")
                continue
            try:
                base64.b64decode(value, validate=True)
            except (ValueError, TypeError):
                violations.append(f"{rel} :: {name}.{key} — 不是合法 base64（{value[:24]!r}）")
                continue
            if len(value) < _MIN_LEN:
                violations.append(
                    f"{rel} :: {name}.{key} — 長度 {len(value)} < {_MIN_LEN}，不像 kubeseal 輸出"
                )

    if violations:
        print("SealedSecret encryptedData 有非法值：")
        for v in violations:
            print(f"  ❌ {v}")
        print()
        print("等待人工密封的欄位請直接不要放進 encryptedData（留空並在註解寫下密封步驟）。")
        print("寫佔位字串會讓 sealed-secrets controller 停在 illegal base64，")
        print("整份 SealedSecret 與其擁有者 Application 都會變成 Degraded。")
        return 1

    print(f"OK: {checked} 個 encryptedData 欄位皆為合法 base64、無佔位字串")
    return 0


if __name__ == "__main__":
    sys.exit(main())
