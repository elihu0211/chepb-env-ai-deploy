#!/usr/bin/env python3
"""換 ghcr.io 映像拉取 token：一次更新兩區的 SealedSecret、本庫 Actions 的 GHCR_TOKEN、
staging Image Updater 用的 argocd/chepb-registry-ghcr。

token 只在記憶體與管線裡，不顯示、不寫檔。直接改的是工作樹、GHCR_TOKEN 與 argocd 那個 Secret；提交、PR、晉升照常做。
叢集存取預設用 kube context，可用 PROD_KUBECTL、STAGING_KUBECTL 換成其他指令（docs/argocd-repository.md）。

用法：python3 scripts/ops/rotate-registry-token.py [--check]
--check：只確認兩區叢集讀得到憑證、控制器解得開封裝結果；不需要 token，什麼都不寫入。
"""

import base64
import getpass
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NAME = "chepb-registry-secret"
UPDATER_SECRET = "chepb-registry-ghcr"  # Image Updater 不接受別的 namespace 的 pullSecret，要另存一份
SVC = "/api/v1/namespaces/sealed-secrets/services/http:sealed-secrets-controller:8080/proxy/v1"
ENVS = {
    "prod": ("chepb", os.environ.get("PROD_KUBECTL", "kubectl --context twcc-prod")),
    "staging": ("chepb-staging", os.environ.get("STAGING_KUBECTL", "kubectl --context envcite-staging")),
}
ACCEPT = ",".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)


def stop(message):
    sys.exit("停止：" + message)


def run(command, data=""):
    return subprocess.run(command, input=data, capture_output=True, text=True, timeout=120, cwd=REPO)


def kube(env, args, data=""):
    result = run(shlex.split(ENVS[env][1]) + args.split(), data)
    if result.returncode:
        stop(f"{env} 叢集指令失敗：{result.stderr.strip()[-200:]}")
    return result.stdout


def http(url, headers, method="GET"):
    request = urllib.request.Request(url, headers={"User-Agent": "registry-token-rotation", **headers}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, b""


def images():
    """兩區 overlay 引用的 ghcr 映像：(repository, digest 或 tag)。"""
    found = set()
    for env in ENVS:
        text = (REPO / f"apps/overlays/{env}/kustomization.yaml").read_text()
        for repository, tag in re.findall(r"newName: ghcr\.io/(\S+)\n\s+newTag: (\S+)", text):
            found.add((repository, tag.split("@", 1)[-1]))
    if not found:
        stop("讀不到映像清單")
    return sorted(found)


def check_token(token):
    status, headers, body = http("https://api.github.com/user", {"Authorization": "Bearer " + token})
    if status != 200:
        stop(f"GitHub 不接受這個 token（HTTP {status}）")
    login = json.loads(body)["login"]
    scopes = [s.strip() for s in (headers.get("X-OAuth-Scopes") or "").split(",") if s.strip()]
    expires = headers.get("github-authentication-token-expiration") or "未設定"
    print(f"帳號 {login}；權限 {scopes}；到期 {expires}")
    if scopes != ["read:packages"]:
        stop("權限必須只有 read:packages")
    basic = base64.b64encode(f"{login}:{token}".encode()).decode()
    unreadable = []
    for repository, ref in images():
        url = f"https://ghcr.io/token?service=ghcr.io&scope=repository:{repository}:pull"
        status, _, body = http(url, {"Authorization": "Basic " + basic})
        if status == 200:
            bearer = json.loads(body)["token"]
            status, _, _ = http(
                f"https://ghcr.io/v2/{repository}/manifests/{ref}",
                {"Authorization": "Bearer " + bearer, "Accept": ACCEPT},
                "HEAD",
            )
        if status != 200:
            unreadable.append(f"{repository}（HTTP {status}）")
    if unreadable:
        stop("讀不到映像：" + "、".join(unreadable))
    print(f"映像可讀 {len(images())} 個")
    return login


def seal(cert, namespace, config):
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": NAME, "namespace": namespace},
        "type": "kubernetes.io/dockerconfigjson",
        "data": {".dockerconfigjson": config},
    }
    result = run(["kubeseal", "--cert", cert, "--format", "yaml"], json.dumps(secret))
    lines = [line for line in result.stdout.split("\n") if line.startswith("    .dockerconfigjson: ")]
    if result.returncode or len(lines) != 1:
        stop("kubeseal 封裝失敗")
    return lines[0]


def patch_updater_secret(config, dry_run):
    patch = json.dumps({"data": {".dockerconfigjson": config}})
    flag = " --dry-run=server" if dry_run else ""
    kube("staging", f"-n argocd patch secret {UPDATER_SECRET} --type merge --patch-file=/dev/stdin -o name{flag}", patch)


def main():
    check_only = "--check" in sys.argv[1:]
    branch = run(["git", "branch", "--show-current"]).stdout.strip()
    if not check_only and branch in ("", "main"):
        stop("請先開分支再執行")

    with tempfile.TemporaryDirectory() as work:
        certs = {}
        for env in ENVS:
            certs[env] = os.path.join(work, f"{env}.pem")
            Path(certs[env]).write_text(kube(env, f"get --raw {SVC}/cert.pem"))

        if check_only:
            token, login = "not-a-token", "check"
            print(f"映像清單 {len(images())} 個")
        else:
            token = getpass.getpass("貼上新的 token（畫面不會顯示）後按 Enter：").strip()
            if not token.startswith("ghp_"):
                stop("這不是 classic token（應以 ghp_ 開頭）")
            login = check_token(token)

        auth = base64.b64encode(f"{login}:{token}".encode()).decode()
        entry = {"username": login, "password": token, "auth": auth}
        config = base64.b64encode(json.dumps({"auths": {"ghcr.io": entry}}).encode()).decode()

        writes = []
        for env, (namespace, _) in ENVS.items():
            path = REPO / f"apps/overlays/{env}/sealed-secrets/{NAME}.yaml"
            line = seal(certs[env], namespace, config)
            text, count = re.subn(r"^    \.dockerconfigjson: .*$", lambda _: line, path.read_text(), flags=re.M)
            if count != 1:
                stop(f"{env} 檔案格式不符")
            kube(env, f"create --raw {SVC}/verify -f -", text)
            print(f"{env}：控制器確認解得開")
            writes.append((path, text))

    if check_only:
        patch_updater_secret(config, dry_run=True)
        print("檢查通過：沒有寫入任何東西")
        return

    for path, text in writes:
        path.write_text(text)
    result = run(["gh", "secret", "set", "GHCR_TOKEN"], token)
    if result.returncode:
        stop("SealedSecret 已寫入，但 GHCR_TOKEN 更新失敗：" + result.stderr.strip()[-200:].replace(token, "***"))
    patch_updater_secret(config, dry_run=False)
    print("兩個 SealedSecret 已寫入工作樹；GHCR_TOKEN 與 argocd Secret 已更新。")
    print("接著提交、開 PR、合併、晉升；確認正常後到 GitHub 撤銷舊 token。")


if __name__ == "__main__":
    main()
