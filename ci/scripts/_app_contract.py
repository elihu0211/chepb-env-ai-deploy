"""應用側契約（deploy-contract.json）的載入——「契約在哪裡」只在這裡寫一次。

契約由應用從程式推導（程式碼庫 backend/scripts/generate_deploy_contract.py），隨 backend 映像的
OCI label `tw.gov.chepb.deploy-contract` 發布（單行 JSON）。部署側的守門只讀它，不讀任何應用原始碼：
每個 overlay 驗它 `images:` 所引用的那張 backend 映像帶的契約，清單與上線映像不會版本錯位。

registry 認證：CI 用 `gitlab-ci-token:$CI_JOB_TOKEN`（程式碼庫的 job token 允許清單含本庫）；
本機用已登入 glab 的 token。
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import urllib.request
from functools import cache
from pathlib import Path
from typing import Any

import yaml

SUPPORTED_SCHEMA = 1
CONTRACT_IMAGE = "backend"
CONTRACT_LABEL = "tw.gov.chepb.deploy-contract"
# 實檢契約的 app overlay：它引用的 backend 映像必須帶契約 label。prod 的映像還沒有 label，
# 正式區切換到本庫、晉升到帶 label 的映像後加入。
CONTRACT_OVERLAYS: tuple[str, ...] = ("apps/overlays/staging",)
REVISION_LABEL = "org.opencontainers.image.revision"

_MANIFEST_TYPES = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    )
)


class ContractError(RuntimeError):
    """取不到契約（映像、label 或 schema）：守門該紅，不能靜默跳過。"""


def image_ref(overlay: str | Path, name: str = CONTRACT_IMAGE) -> str:
    """overlay kustomization.yaml 的 `images:` 中 name 對應的 `<repo>:<tag>` 或 `<repo>@<digest>`。"""
    kpath = Path(overlay) / "kustomization.yaml"
    doc = yaml.safe_load(kpath.read_text(encoding="utf-8")) or {}
    for img in doc.get("images") or []:
        if img.get("name") != name:
            continue
        repo = img.get("newName") or name
        if img.get("digest"):
            return f"{repo}@{img['digest']}"
        if img.get("newTag"):
            return f"{repo}:{img['newTag']}"
    raise ContractError(f"{kpath} 的 images: 沒有 {name} 的 newTag／digest")


def _credentials() -> tuple[str, str]:
    if os.environ.get("CI_JOB_TOKEN"):
        return "gitlab-ci-token", os.environ["CI_JOB_TOKEN"]
    proc = subprocess.run(["glab", "config", "get", "token", "--host", "gitlab.com"], capture_output=True, text=True)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise ContractError("沒有 CI_JOB_TOKEN，也取不到 glab 的 gitlab.com token（先 glab auth login）")
    return "oauth2", proc.stdout.strip()


def _get(url: str, headers: dict[str, str]) -> Any:
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
        return json.load(resp)


def image_labels(ref: str) -> dict[str, str]:
    """registry v2 API 讀映像 config 的 Labels（GitLab registry，token 走 jwt/auth）。"""
    host, _, rest = ref.partition("/")
    if "@" in rest:
        repo, reference = rest.split("@", 1)
    else:
        repo, _, reference = rest.rpartition(":")
    user, secret = _credentials()
    basic = base64.b64encode(f"{user}:{secret}".encode()).decode()
    try:
        token = _get(
            f"https://gitlab.com/jwt/auth?service=container_registry&scope=repository:{repo}:pull",
            {"Authorization": f"Basic {basic}"},
        )["token"]
        headers = {"Authorization": f"Bearer {token}", "Accept": _MANIFEST_TYPES}
        manifest = _get(f"https://{host}/v2/{repo}/manifests/{reference}", headers)
        if "manifests" in manifest:  # index：契約只有一份，取第一個平台
            manifest = _get(f"https://{host}/v2/{repo}/manifests/{manifest['manifests'][0]['digest']}", headers)
        config = _get(f"https://{host}/v2/{repo}/blobs/{manifest['config']['digest']}", headers)
    except (OSError, KeyError, ValueError) as exc:
        raise ContractError(f"讀不到 {ref} 的映像 config：{exc}") from exc
    return (config.get("config") or {}).get("Labels") or {}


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
