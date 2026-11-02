"""應用側契約（deploy-contract.json）的載入——「契約在哪裡」只在這裡寫一次。

契約由應用從程式推導並發布（backend/scripts/generate_deploy_contract.py）；部署側的守門只讀它，
不讀任何應用原始碼。部署倉拆出後，用環境變數 CHEPB_APP_CONTRACT 指向隨 release 發布的 artifact。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from _paths import REPO_ROOT

DEFAULT_CONTRACT = REPO_ROOT / "backend" / "deploy-contract.json"
SUPPORTED_SCHEMA = 1


def contract_path() -> Path:
    return Path(os.environ.get("CHEPB_APP_CONTRACT") or DEFAULT_CONTRACT)


def load() -> dict[str, Any]:
    """讀契約；找不到或 schema 不支援就拋錯（守門找不到契約該紅，不能靜默跳過）。"""
    path = contract_path()
    if not path.is_file():
        raise FileNotFoundError(f"找不到應用契約 {path}")
    contract = json.loads(path.read_text(encoding="utf-8"))
    if contract.get("schema_version") != SUPPORTED_SCHEMA:
        raise ValueError(f"契約 schema_version {contract.get('schema_version')} 不是支援的 {SUPPORTED_SCHEMA}")
    return contract
