"""應用側契約（deploy-contract.json）的載入——「契約在哪裡」只在這裡寫一次。

契約由應用從程式推導（程式碼庫 backend/scripts/generate_deploy_contract.py），隨 backend 映像的
OCI label `tw.gov.chepb.deploy-contract` 發布（單行 JSON）。部署側的守門只讀它，不讀任何應用原始碼：
每個 overlay 驗它 `images:` 所引用的那張 backend 映像帶的契約，清單與上線映像不會版本錯位。

registry 的讀取與認證見 _registry.py。prod 的 `newTag` 是 `<tag>@<digest>`，讀的就是那個 digest。
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

import _registry
import yaml

SUPPORTED_SCHEMA = 1
CONTRACT_IMAGE = "backend"
CONTRACT_LABEL = "tw.gov.chepb.deploy-contract"
# 實檢契約的 app overlay：它引用的 backend 映像必須帶契約 label。
CONTRACT_OVERLAYS: tuple[str, ...] = ("apps/overlays/staging", "apps/overlays/prod")
REVISION_LABEL = "org.opencontainers.image.revision"

class ContractError(RuntimeError):
    """取不到契約（映像、label 或 schema）：守門該紅，不能靜默跳過。"""


def image_ref_in(text: str, where: str, name: str = CONTRACT_IMAGE) -> str:
    """kustomization.yaml 內容的 `images:` 中 name 對應的 `<repo>:<tag>`、`<repo>:<tag>@<digest>` 或 `<repo>@<digest>`。"""
    doc = yaml.safe_load(text) or {}
    for img in doc.get("images") or []:
        if img.get("name") != name:
            continue
        repo = img.get("newName") or name
        if img.get("digest"):
            return f"{repo}@{img['digest']}"
        if img.get("newTag"):
            return f"{repo}:{img['newTag']}"
    raise ContractError(f"{where} 的 images: 沒有 {name} 的 newTag／digest")


def image_ref(overlay: str | Path, name: str = CONTRACT_IMAGE) -> str:
    kpath = Path(overlay) / "kustomization.yaml"
    return image_ref_in(kpath.read_text(encoding="utf-8"), str(kpath), name)


def image_labels(ref: str) -> dict[str, str]:
    try:
        return _registry.labels(ref)
    except _registry.RegistryError as exc:
        raise ContractError(str(exc)) from exc


def parse(raw: str | None, ref: str) -> dict[str, Any]:
    if not raw:
        raise ContractError(f"{ref} 沒有 label {CONTRACT_LABEL}（映像早於契約 label，或建置漏掉）")
    try:
        contract = json.loads(raw)
    except ValueError as exc:
        raise ContractError(f"{ref} 的 {CONTRACT_LABEL} 不是合法 JSON：{exc}") from exc
    if contract.get("schema_version") != SUPPORTED_SCHEMA:
        raise ContractError(f"{ref} 的契約 schema_version {contract.get('schema_version')} 不是支援的 {SUPPORTED_SCHEMA}")
    return contract


@cache
def load(overlay: str) -> tuple[str, dict[str, Any]]:
    """overlay 所引用 backend 映像的契約；回傳 (映像 ref＋revision 說明, 契約)。"""
    ref = image_ref(overlay)
    labels = image_labels(ref)
    contract = parse(labels.get(CONTRACT_LABEL), ref)
    revision = labels.get(REVISION_LABEL)
    return (f"{ref}（{revision[:12]}）" if revision else ref), contract


def _selftest() -> int:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        k = Path(tmp) / "kustomization.yaml"
        k.write_text("images:\n  - {name: frontend, newTag: fe-1}\n  - {name: backend, newName: r.io/a/backend, newTag: bk-1}\n")
        assert image_ref(tmp) == "r.io/a/backend:bk-1", image_ref(tmp)
        k.write_text("images:\n  - {name: backend, newName: r.io/a/backend, digest: 'sha256:ab'}\n")
        assert image_ref(tmp) == "r.io/a/backend@sha256:ab"
        k.write_text("images:\n  - {name: frontend, newTag: fe-1}\n")
        try:
            image_ref(tmp)
        except ContractError:
            pass
        else:
            raise AssertionError("沒有 backend 映像必須報錯")
    assert parse('{"schema_version": 1, "backend": {}}', "x") == {"schema_version": 1, "backend": {}}
    for bad in (None, "", "{not json", '{"schema_version": 2}'):
        try:
            parse(bad, "x")
        except ContractError:
            continue
        raise AssertionError(f"label {bad!r} 必須報錯，不能靜默放行")
    print("[_app_contract] selftest OK")
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(_selftest() if sys.argv[1:] == ["--selftest"] else 2)
