#!/usr/bin/env python3
"""tests/waf/run.sh 的五個步驟：抽出部署設定、假後端、送請求、上傳大檔、檢查日誌。

所有憑證都是假值，共同帶 MARK；容器輸出的任何一行出現 MARK 就是外洩。
"""

import http.client
import http.server
import json
import os
import re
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

# (路徑, 檔案大小, 超過的本體上限)。廢清書的兩條上傳路徑收得下 20 MiB 的檔案，但仍有上限；其他路徑維持映像預設的
# 12.5 MiB。引擎是 DetectionOnly，超過上限也要完整到後端，只在日誌記下超過哪個上限；切成 On 時改為期望 413。
MIB = 2**20
WASTE_REVIEW_LIMIT = 23068672
DEFAULT_LIMIT = 13107200
RECOGNITION = "/api/v1/waste-review/recognition/cases"
ATTACHMENT = "/api/v1/waste-review/cases/00000000-0000-0000-0000-000000000001/attachments/upload"
UPLOADS = [
    (RECOGNITION, 20 * MIB, None),
    (ATTACHMENT, 20 * MIB, None),
    (RECOGNITION, 23 * MIB, WASTE_REVIEW_LIMIT),
    (ATTACHMENT, 23 * MIB, WASTE_REVIEW_LIMIT),
    ("/api/v1/waste-review/cases", 13 * MIB, DEFAULT_LIMIT),
]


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

    def do_POST(self):
        received = 0
        while chunk := self.rfile.read(min(MIB, int(self.headers["Content-Length"]) - received)):
            received += len(chunk)
        self.send_response(401)
        self.send_header("X-Received", str(received))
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


def upload(host):
    wrong = []
    for index, (path, size, _) in enumerate(UPLOADS):
        body = (
            b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n" + bytes(size) + b"\r\n--x--\r\n"
        )
        headers = {
            "Host": "waf.example.test",
            "Content-Type": "multipart/form-data; boundary=x",
            "X-Upload": str(index),
        }
        conn = http.client.HTTPConnection(host, 8080, timeout=30)
        try:
            conn.request("POST", path, body, headers)
            response = conn.getresponse()
            status, received = response.status, response.getheader("X-Received")
        except OSError as error:
            status, received = error, None
        conn.close()
        if received != str(len(body)):
            wrong.append(f"{path} {size // MIB} MiB：該完整到後端，實際 {status}，後端收到 {received}")
    # 傳到一半就斷線。WAF 收到的檔案同樣不完整，run.sh 確認它也不留在容器裡。
    conn = http.client.HTTPConnection(host, 8080, timeout=30)
    conn.putrequest("POST", ATTACHMENT)
    conn.putheader("Content-Type", "multipart/form-data; boundary=x")
    conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body[: 5 * MIB])
    conn.close()
    if wrong:
        sys.exit("\n".join(["✗ WAF 上傳", *wrong]))
    print(f"✓ {len(UPLOADS)} 個上傳請求都完整到後端")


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
    entries, uploads = {}, {}
    for line in lines:
        if line.startswith('{"transaction"'):
            entry = json.loads(line)
            entries[entry["request"]["request_line"].split()[1].rsplit("/", 1)[-1]] = entry
            uploads[entry["request"]["headers"].get("X-Upload")] = entry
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
    for index, (path, size, limit) in enumerate(UPLOADS):
        entry = uploads.get(str(index))
        if entry is None:
            errors.append(f"{path} {size // MIB} MiB：稽核日誌沒有這筆請求")
            continue
        found = set(re.findall(r"larger than the configured limit \((\d+)\)", json.dumps(entry["audit_data"])))
        if found != ({str(limit)} if limit else set()):
            errors.append(f"{path} {size // MIB} MiB：該超過的上限是 {limit}，日誌記的是 {sorted(found)}")
    if errors:
        sys.exit("\n".join(["✗ WAF 稽核日誌", *errors]))
    print(f"✓ {len(CASES)} 個請求都有稽核紀錄，憑證沒有出現在任何一行；{len(UPLOADS)} 個上傳的本體上限正確")


if __name__ == "__main__":
    step, *args = sys.argv[1:]
    if step == "backend":
        http.server.ThreadingHTTPServer(("", 8000), Backend).serve_forever()
    {"extract": extract, "send": send, "upload": upload, "check": check}[step](*args)
