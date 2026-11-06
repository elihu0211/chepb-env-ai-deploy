"""GitLab container registry 的唯讀查詢（v2 API）——「怎麼讀 registry」只在這裡寫一次。

認證：CI 用 `gitlab-ci-token:$CI_JOB_TOKEN`（程式碼庫的 job token 允許清單含本庫）；本機用已登入 glab 的 token。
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
import urllib.request
from typing import Any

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


def _credentials() -> tuple[str, str]:
    if os.environ.get("CI_JOB_TOKEN"):
        return "gitlab-ci-token", os.environ["CI_JOB_TOKEN"]
    proc = subprocess.run(["glab", "config", "get", "token", "--host", "gitlab.com"], capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RegistryError("沒有 CI_JOB_TOKEN，也取不到 glab 的 gitlab.com token（先 glab auth login）")
    return "oauth2", proc.stdout.strip()


class _StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """跨 host redirect（如 GitLab Container Registry 302 導向 GCS Presigned URL）時剝除 Authorization header，避免 GCS 噴 401。"""

    def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> urllib.request.Request | None:
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old_host = urllib.parse.urlsplit(req.full_url).netloc
        new_host = urllib.parse.urlsplit(newurl).netloc
        if old_host != new_host:
            # 移除不分大小寫的 authorization header
            auth_keys = [k for k in new_req.headers if k.lower() == "authorization"]
            for k in auth_keys:
                del new_req.headers[k]
        return new_req


_OPENER = urllib.request.build_opener(_StripAuthOnRedirect)


def _open(url: str, headers: dict[str, str], attempts: int = 3) -> tuple[bytes, Any]:
    # gitlab.com 的 jwt/auth 連續取 token 時偶發 401（同一請求重試即成功），所以 401 也重試；
    # 次數有限，真的沒權限仍會失敗。
    for attempt in range(1, attempts + 1):
        try:
            with _OPENER.open(urllib.request.Request(url, headers=headers), timeout=30) as resp:
                return resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            # 404 是確定的答案（manifest 不存在），重試只會多等；其餘狀態碼（含偶發 401）照常重試。
            if exc.code == 404 or attempt == attempts:
                raise
            time.sleep(2 * attempt)
        except OSError:
            if attempt == attempts:
                raise
            time.sleep(2 * attempt)
    raise AssertionError("unreachable")


def _headers(repo: str) -> dict[str, str]:
    user, secret = _credentials()
    basic = base64.b64encode(f"{user}:{secret}".encode()).decode()
    body, _ = _open(
        f"https://gitlab.com/jwt/auth?service=container_registry&scope=repository:{repo}:pull",
        {"Authorization": f"Basic {basic}"},
    )
    return {"Authorization": f"Bearer {json.loads(body)['token']}", "Accept": _MANIFEST_TYPES}


def digest(ref: str) -> str:
    """ref 目前指向的 manifest（多平台時是 index）的 digest。"""
    host, repo, reference = split_ref(ref)
    try:
        body, _ = _open(f"https://{host}/v2/{repo}/manifests/{reference}", _headers(repo))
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
        body, _ = _open(f"https://{host}/v2/{repo}/manifests/{reference}", _headers(repo))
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
        headers = _headers(repo)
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
    print("[_registry] selftest OK")
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(_selftest() if sys.argv[1:] == ["--selftest"] else 2)
