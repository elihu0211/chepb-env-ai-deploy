"""GHCR（ghcr.io）的唯讀查詢（OCI /v2 API）——「怎麼讀 registry」只在這裡寫一次。

認證：環境變數 `GHCR_TOKEN`（有 `read:packages` 的 PAT，或已授權本庫 Actions 存取該套件的 GITHUB_TOKEN）；
本機沒設時取已登入 gh 的 token（`gh auth refresh -s read:packages` 補 scope）。GHCR 不驗使用者名稱。
ref 接受 `<repo>:<tag>`、`<repo>@<digest>`、`<repo>:<tag>@<digest>`（後者以 digest 為準）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

REGISTRY_HOST = "ghcr.io"

_MANIFEST_TYPES = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    )
)


class RegistryError(RuntimeError):
    """讀不到 registry：呼叫端的守門該紅，不能靜默跳過。"""


def split_ref(ref: str) -> tuple[str, str, str]:
    """`<host>/<repo>[:tag][@digest]` → (host, repo, reference)；有 digest 時 reference 是 digest。"""
    name, _, digest = ref.partition("@")
    host, _, path = name.partition("/")
    last = path.rsplit("/", 1)[-1]
    repo, tag = (path.rsplit(":", 1) if ":" in last else (path, ""))
    if not (digest or tag):
        raise RegistryError(f"{ref} 沒有 tag 也沒有 digest")
    return host, repo, digest or tag


def _token() -> str:
    if os.environ.get("GHCR_TOKEN"):
        return os.environ["GHCR_TOKEN"]
    proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RegistryError("沒有 GHCR_TOKEN，也取不到 gh 的 token（先 gh auth login，再 gh auth refresh -s read:packages）")
    return proc.stdout.strip()


class _StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """跨 host redirect（blob 會導向 CDN 的簽章 URL）時剝除 Authorization header：簽章 URL 同時帶認證會被拒。"""

    def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> urllib.request.Request | None:
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        if urllib.parse.urlsplit(req.full_url).netloc != urllib.parse.urlsplit(newurl).netloc:
            for key in [k for k in new_req.headers if k.lower() == "authorization"]:
                del new_req.headers[key]
        return new_req


_OPENER = urllib.request.build_opener(_StripAuthOnRedirect)


def _open(url: str, headers: dict[str, str], attempts: int = 3) -> tuple[bytes, Any]:
    # 連線錯誤、429、5xx 重試；其餘 4xx（401／403／404）是確定的答案，重試只會多等。
    for attempt in range(1, attempts + 1):
        try:
            with _OPENER.open(urllib.request.Request(url, headers=headers), timeout=30) as resp:
                return resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            if (exc.code < 500 and exc.code != 429) or attempt == attempts:
                raise
        except OSError:
            if attempt == attempts:
                raise
        time.sleep(2 * attempt)
    raise AssertionError("unreachable")


def _headers(host: str, repo: str) -> dict[str, str]:
    if host != REGISTRY_HOST:
        raise RegistryError(f"只支援 {REGISTRY_HOST}，收到 {host}")
    basic = base64.b64encode(f"token:{_token()}".encode()).decode()
    try:
        body, _ = _open(
            f"https://{host}/token?service={host}&scope=repository:{repo}:pull",
            {"Authorization": f"Basic {basic}"},
        )
    except urllib.error.HTTPError as exc:
        raise RegistryError(f"向 {host} 換 {repo} 的 pull token 失敗：HTTP {exc.code}（token 缺 read:packages，或沒有該套件的讀取權）") from exc
    return {"Authorization": f"Bearer {json.loads(body)['token']}", "Accept": _MANIFEST_TYPES}


def digest(ref: str) -> str:
    """ref 目前指向的 manifest（多平台時是 index）的 digest。"""
    host, repo, reference = split_ref(ref)
    try:
        body, _ = _open(f"https://{host}/v2/{repo}/manifests/{reference}", _headers(host, repo))
    except (OSError, KeyError, ValueError) as exc:
        raise RegistryError(f"讀不到 {ref} 的 manifest：{exc}") from exc
    return "sha256:" + hashlib.sha256(body).hexdigest()


def exists(ref: str) -> bool:
    """ref 指向的 manifest 是否仍在 registry。

    True＝在；False＝registry 明確回 404（或回應不像 manifest）；讀不到（認證、連線、5xx）raise
    RegistryError——「無法確認」不能當成「不存在」或「存在」，呼叫端要分開報。
    ref 帶 digest 時還驗回應內容的 sha256 等於該 digest（被重推或截斷的回應不算數）。
    """
    host, repo, reference = split_ref(ref)
    try:
        body, _ = _open(f"https://{host}/v2/{repo}/manifests/{reference}", _headers(host, repo))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise RegistryError(f"讀不到 {ref} 的 manifest：HTTP {exc.code}") from exc
    except (OSError, KeyError, ValueError) as exc:
        raise RegistryError(f"讀不到 {ref} 的 manifest：{exc}") from exc
    try:
        doc = json.loads(body)
    except ValueError:
        return False
    if not (isinstance(doc, dict) and "schemaVersion" in doc and ("config" in doc or "manifests" in doc)):
        return False
    return not reference.startswith("sha256:") or "sha256:" + hashlib.sha256(body).hexdigest() == reference


def labels(ref: str) -> dict[str, str]:
    """映像 config 的 Labels；index 取第一個平台（label 各平台相同）。"""
    host, repo, reference = split_ref(ref)
    try:
        headers = _headers(host, repo)
        manifest = json.loads(_open(f"https://{host}/v2/{repo}/manifests/{reference}", headers)[0])
        if "manifests" in manifest:
            first = manifest["manifests"][0]["digest"]
            manifest = json.loads(_open(f"https://{host}/v2/{repo}/manifests/{first}", headers)[0])
        config = json.loads(_open(f"https://{host}/v2/{repo}/blobs/{manifest['config']['digest']}", headers)[0])
    except (OSError, KeyError, ValueError) as exc:
        raise RegistryError(f"讀不到 {ref} 的映像 config：{exc}") from exc
    return (config.get("config") or {}).get("Labels") or {}


def _selftest() -> int:
    d = "sha256:" + "a" * 64
    assert split_ref("r.io/g/p/backend:bk-1") == ("r.io", "g/p/backend", "bk-1")
    assert split_ref(f"r.io/g/p/backend@{d}") == ("r.io", "g/p/backend", d)
    assert split_ref(f"r.io/g/p/backend:bk-1@{d}") == ("r.io", "g/p/backend", d)
    assert split_ref("localhost:5002/a/b:t") == ("localhost:5002", "a/b", "t")
    try:
        split_ref("r.io/g/backend")
    except RegistryError:
        pass
    else:
        raise AssertionError("沒有 tag／digest 必須報錯")
    try:
        _headers("registry.example.com", "a/b")
    except RegistryError:
        pass
    else:
        raise AssertionError("非 ghcr.io 必須報錯，不能拿 GHCR 的 token 去打別的 host")
    print("[_registry] selftest OK")
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(_selftest() if sys.argv[1:] == ["--selftest"] else 2)
