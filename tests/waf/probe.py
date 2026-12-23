#!/usr/bin/env python3
"""tests/waf/run.sh 的四個步驟：抽出部署設定、假後端、送請求、檢查日誌。

所有憑證都是假值，共同帶 MARK；容器輸出的任何一行出現 MARK 就是外洩。
"""

import http.client
import http.server
import json
import os
import socket
import sys
import time
import urllib.parse

MARK = "FAKECREDENTIAL"
RULES = "REQUEST-900-EXCLUSION-RULES-BEFORE-CRS.conf"
MASKED = {"cookie", "authorization", "set-cookie"}
COOKIE = f"theme=dark; access_token={MARK}; refresh_token={MARK}"
BEARER = f"Bearer {MARK}"

# 名稱: (Cookie, Authorization, 期望狀態碼, 必須仍有規則命中的變數)
# 401／500 由後端回；502 是後端不回應就斷線，由 Apache 產生。attack-* 的值會命中 CRS：CRS 會把比對到的值
# 抄進 messages 與 error log。*-other-cookie 另外確認同一個請求裡其他 Cookie 仍受檢查。
CASES = {
    "401": (COOKIE, BEARER, 401, None),
    "500": (COOKIE, BEARER, 500, None),
    "502": (COOKIE, BEARER, 502, None),
    "attack-access-token": (f"access_token=<script>alert('{MARK}')</script>", BEARER, 401, None),
    "attack-refresh-token": (f"refresh_token={MARK}' OR 1=1 UNION SELECT 1 FROM users--", BEARER, 401, None),
    "attack-source-preview": (f"source_preview=<script>alert('{MARK}')</script>", BEARER, 401, None),
    "attack-authorization": (COOKIE, f"Bearer <script>alert('{MARK}')</script>", 401, None),
    "attack-traversal-cookie": (f"x=/../../etc/passwd; access_token={MARK}", BEARER, 401, None),
    "attack-other-cookie": (f"x=<script>alert(1)</script>; access_token={MARK}", BEARER, 401, "REQUEST_COOKIES:x"),
}


def extract(out):
    import yaml

    docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
    pod = next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    env = {e["name"]: e["value"] for e in container["env"]}
    mount = next(m for m in container["volumeMounts"] if m.get("subPath") == RULES)
    ctx = pod["securityContext"]
    files = {
        "image": container["image"],
        "env": "".join(f"{k}={v}\n" for k, v in env.items()),
        "user": f"{ctx['runAsUser']}:{ctx['runAsGroup']}",
        "backend-host": urllib.parse.urlsplit(env["BACKEND"]).hostname,
        "rules-path": mount["mountPath"],
        "rules.conf": next(d for d in docs if d["kind"] == "ConfigMap")["data"][RULES],
    }
    for name, text in files.items():
        path = os.path.join(out, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, 0o644)
    os.chmod(out, 0o755)


class Backend(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        status = CASES[self.path.rsplit("/", 1)[-1]][2]
        if status == 502:
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.send_response(status)
        self.send_header("Set-Cookie", f"access_token={MARK}; Path=/; HttpOnly")
        self.send_header("Set-Cookie", f"refresh_token={MARK}; Path=/; HttpOnly")
        self.send_header("X-Kept", "response")
        self.send_header("Content-Length", "0")
        self.end_headers()


def send(host):
    for _ in range(60):
        try:
            if get(host, "/healthz", {}) == 200:
                break
        except OSError:
            pass
        time.sleep(0.5)
    else:
        sys.exit("WAF 沒有就緒")
    wrong = []
    for name, (cookie, authorization, want, _) in CASES.items():
        got = get(host, f"/api/{name}", {"Cookie": cookie, "Authorization": authorization, "X-Kept": "request"})
        if got != want:
            wrong.append(f"{name}：狀態碼 {got}，期望 {want}")
    if wrong:
        sys.exit("\n".join(wrong))


def get(host, path, headers):
    conn = http.client.HTTPConnection(host, 8080, timeout=10)
    conn.request(
        "GET", path, headers={"Host": "waf.example.test", "User-Agent": "waf-test", "Accept": "*/*", **headers}
    )
    status = conn.getresponse().status
    conn.close()
    return status


def check(*paths):
    lines = []
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines += f
    errors = [f"憑證外洩：{line.strip()[:400]}" for line in lines if MARK in line]
    entries = {}
    for line in lines:
        if line.startswith('{"transaction"'):
            entry = json.loads(line)
            entries[entry["request"]["request_line"].split()[1].rsplit("/", 1)[-1]] = entry
    # 沒有紀錄也就沒有外洩：先確認每個請求都有紀錄，且診斷資訊還在。
    for name, (_, _, status, hit) in CASES.items():
        entry = entries.get(name)
        if entry is None:
            errors.append(f"{name}：稽核日誌沒有這筆請求")
            continue
        request, response = entry["request"]["headers"], entry["response"]["headers"]
        want = {"Cookie", "Authorization"} | (set() if status == 502 else {"Set-Cookie"})
        for header, value in [*request.items(), *response.items()]:
            if header.lower() in MASKED:
                want.discard(header)
                if value.strip("*"):
                    errors.append(f"{name}：{header} 沒有遮蔽")
        if want:
            errors.append(f"{name}：紀錄裡少了 {sorted(want)}，無從確認遮蔽")
        if request.get("X-Kept") != "request" or (status != 502 and response.get("X-Kept") != "response"):
            errors.append(f"{name}：其他標頭沒有保留")
        if entry["response"]["status"] != status:
            errors.append(f"{name}：狀態碼沒有保留")
        if hit and not any(hit in m for m in entry["audit_data"].get("messages", [])):
            errors.append(f"{name}：{hit} 應該仍受 CRS 檢查，卻沒有命中")
    if errors:
        sys.exit("\n".join(["✗ WAF 稽核日誌", *errors]))
    print(f"✓ {len(CASES)} 個請求都有稽核紀錄，憑證沒有出現在任何一行")


if __name__ == "__main__":
    step, *args = sys.argv[1:]
    if step == "backend":
        http.server.ThreadingHTTPServer(("", 8000), Backend).serve_forever()
    {"extract": extract, "send": send, "check": check}[step](*args)
