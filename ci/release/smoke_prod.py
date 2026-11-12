#!/usr/bin/env python3
"""prod 晉升後的 smoke test 與「要不要回退」的判定（docs/promote-prod.md「晉升後 smoke test 與自動回退」）。

CI 在 pull 模式下沒有叢集存取，所以只從公網打 prod 的對外網址（components/cluster-domain 的 url-prod），做這幾件事：
  frontend   GET /                                  前端靜態站回 200
  login      Keycloak 本地登入表單 → SSO callback    拿到 access_token cookie，/auth/me 回 200
  version    /auth/me 回應的 X-Build-Commit          給了預期 commit 時，必須是該 backend 映像的 commit
  retrieval  POST /api/v1/knowledge/retrieval        登入後一次檢索，要有命中片段
  qa         POST /api/v1/citizen-qa/agui            公開端點一次問答，AG-UI 串流要 RUN_FINISHED 且有答案
`/api/v1/health` 經公網一律 404（apps/overlays/prod/gateway/httproute-api.yaml：它會洩露 commit 與依賴狀態），
所以版本訊號改走登入後的 `/api/v1/auth/me`：它的回應標頭 X-Build-Commit 是服務中映像的 GIT_COMMIT（短 SHA），
與 backend 映像 label org.opencontainers.image.revision（完整 SHA）同一次建置寫入，比對用「前綴相符」。
晉升前的映像若還沒有這個標頭，基準的 version 檢查就不是嚴格模式，verify-prod-promotion.sh 退回固定等待。

回退只在「退步」時觸發：同一項檢查在晉升前（baseline）通過、晉升後失敗。晉升前就失敗的（LLM 上游被封鎖、
沒設登入帳號……）回退也修不好，不回退，只回報。

用法（設定一律走環境變數，密碼不進 argv、不進輸出）：
  smoke_prod.py run --out FILE [--attempts N] [--interval S] [--base-url URL] [--expect-commit SHA]
                                                         全過 exit 0，否則 1；結果都寫進 FILE
  smoke_prod.py revision --git-ref REF                  REF 的 prod overlay 所引用 backend 映像的完整 revision
  smoke_prod.py supports-version --baseline FILE        基準有嚴格通過 version 檢查（映像有 X-Build-Commit）→ 0，否則 1
  smoke_prod.py verdict --baseline FILE --after FILE     全過 0；有退步 10；只有晉升前就有的失敗 11
  smoke_prod.py --selftest
環境變數：SMOKE_USER、SMOKE_PASSWORD（Keycloak 本地測試帳號）、SMOKE_DEPT_CODE（檢索的科室，可省）、
SMOKE_RETRIEVAL_QUERY、SMOKE_QA_QUESTION、SMOKE_QA_TIMEOUT（秒）、SMOKE_BASE_URL（覆寫網址）。
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

# 公民問答端點擋空白與 curl／python-requests 這類通用工具的 User-Agent（qa_router._citizen_qa_rate_limit），
# 這裡用自己的名稱，prod 的日誌也找得到這些請求。
USER_AGENT = "chepb-release-smoke/1.0"
DOMAIN_FILE = "components/cluster-domain/cluster-domain.yaml"
CHECKS = ("frontend", "login", "version", "retrieval", "qa")
EXIT_REGRESSION = 10
EXIT_PREEXISTING = 11
QA_RATE_LIMIT_MAX_WAIT = 70  # 公民問答的 IP 限流是每分鐘 10 次；429 最多等這麼久再試一次


class SmokeError(RuntimeError):
    """檢查沒過；訊息就是回報給人看的原因。"""


class RateLimited(SmokeError):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"HTTP 429（Retry-After {retry_after}s）")
        self.retry_after = retry_after


@dataclass
class Resp:
    status: int
    url: str
    headers: dict[str, str]
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError as exc:
            raise SmokeError(f"回應不是 JSON：{self.text[:120]!r}") from exc


class Http:
    """帶 cookie jar 的最小 HTTP 客戶端（stdlib）。登入拿到的 cookie 留在同一個實例，給後面的檢查用。"""

    def __init__(self, timeout: float = 30.0) -> None:
        self.jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.timeout = timeout
        self.build_commit = ""  # check_login 讀到的 /auth/me 回應標頭 X-Build-Commit

    def _open(self, method: str, url: str, data: bytes | None, headers: dict[str, str], timeout: float) -> Resp:
        req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": USER_AGENT, **headers})
        try:
            with self._opener.open(req, timeout=timeout) as r:
                return Resp(r.status, r.geturl(), {k.lower(): v for k, v in r.headers.items()}, r.read())
        except urllib.error.HTTPError as exc:
            return Resp(exc.code, exc.geturl() or url, {k.lower(): v for k, v in exc.headers.items()}, exc.read())
        except (urllib.error.URLError, OSError) as exc:
            raise SmokeError(f"{method} {urllib.parse.urlsplit(url).path} 連不上：{exc}") from exc

    def get(self, url: str) -> Resp:
        return self._open("GET", url, None, {}, self.timeout)

    def post_form(self, url: str, fields: dict[str, str]) -> Resp:
        body = urllib.parse.urlencode(fields).encode()
        return self._open("POST", url, body, {"Content-Type": "application/x-www-form-urlencoded"}, self.timeout)

    def post_json(self, url: str, payload: dict[str, Any]) -> Resp:
        body = json.dumps(payload).encode()
        return self._open("POST", url, body, {"Content-Type": "application/json", "Accept": "application/json"}, self.timeout)

    def sse(self, url: str, payload: dict[str, Any], timeout_s: float) -> Iterator[dict[str, Any]]:
        """POST 並逐行讀 SSE，每個 `data:` 行 yield 一個事件。整體超過 timeout_s 就放棄。"""
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream", "User-Agent": USER_AGENT}
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers=headers)
        end = time.monotonic() + timeout_s
        try:
            stream = self._opener.open(req, timeout=60)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise RateLimited(int(exc.headers.get("Retry-After") or QA_RATE_LIMIT_MAX_WAIT)) from exc
            raise SmokeError(f"HTTP {exc.code}：{exc.read()[:120]!r}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise SmokeError(f"POST {urllib.parse.urlsplit(url).path} 連不上：{exc}") from exc
        try:
            with stream:
                for raw in stream:
                    if time.monotonic() > end:
                        raise SmokeError(f"串流超過 {timeout_s:.0f}s 仍未結束")
                    line = raw.decode("utf-8", "replace").strip()
                    if line.startswith("data:"):
                        try:
                            yield json.loads(line[5:].strip())
                        except ValueError:
                            continue
        except OSError as exc:
            raise SmokeError(f"串流中斷：{exc}") from exc

    def has_cookie(self, name: str) -> bool:
        return any(c.name == name for c in self.jar)


@dataclass
class Config:
    base_url: str
    user: str = ""
    password: str = field(default="", repr=False)
    dept_code: str = ""
    retrieval_query: str = "廢棄物清理法"
    qa_question: str = "事業廢棄物是什麼？"
    qa_timeout: float = 150.0
    expect_commit: str = ""  # 預期服務中的 backend 映像 revision（完整 SHA）；空＝不驗版本


def read_base_url(domain_file: str | Path = DOMAIN_FILE) -> str:
    """對外網址的唯一來源是 cluster-domain 的 url-prod，這裡不再手寫一份。"""
    import yaml

    data = (yaml.safe_load(Path(domain_file).read_text(encoding="utf-8")) or {}).get("data") or {}
    url = data.get("url-prod")
    if not url:
        raise SmokeError(f"{domain_file} 沒有 data.url-prod")
    return str(url).rstrip("/")


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, Any]] = []
        self._cur: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag == "form":
            self._cur = {"action": a.get("action", ""), "inputs": {}, "has_password": False}
            self.forms.append(self._cur)
        elif tag == "input" and self._cur is not None and a.get("name"):
            self._cur["inputs"][a["name"]] = a.get("value", "")
            if a.get("type") == "password":
                self._cur["has_password"] = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._cur = None


def find_login_form(html: str) -> tuple[str, dict[str, str]] | None:
    """Keycloak 本地登入頁的表單：回傳 (action, 除帳密外的隱藏欄位)；沒有帶密碼欄位的表單就是 None。"""
    parser = _FormParser()
    parser.feed(html)
    for form in parser.forms:
        if form["has_password"]:
            hidden = {k: v for k, v in form["inputs"].items() if k not in ("username", "password")}
            return form["action"], hidden
    return None


def _snippet(r: Resp) -> str:
    return r.text[:120].replace("\n", " ")


def check_frontend(cfg: Config, http: Any) -> str:
    r = http.get(f"{cfg.base_url}/")
    if r.status != 200:
        raise SmokeError(f"GET / 回 HTTP {r.status}")
    if "text/html" not in r.headers.get("content-type", ""):
        raise SmokeError(f"GET / 的 content-type 不是 html：{r.headers.get('content-type')}")
    return "200 html"


def check_login(cfg: Config, http: Any) -> str:
    if not cfg.user or not cfg.password:
        raise SmokeError("未設定 SMOKE_USER／SMOKE_PASSWORD（CI 變數，docs/promote-prod.md）")
    # idp_hint= 留空：略過 HRD，直接顯示 Keycloak 本地登入表單（api/v1/auth.py sso_login）。
    r = http.get(f"{cfg.base_url}/api/v1/auth/sso/login?idp_hint=")
    if r.status != 200:
        raise SmokeError(f"SSO 登入頁回 HTTP {r.status}（停在 {urllib.parse.urlsplit(r.url).path}）")
    form = find_login_form(r.text)
    if form is None:
        raise SmokeError(f"登入頁找不到帳密表單（停在 {urllib.parse.urlsplit(r.url).path}，可能導向 IdP 或 Keycloak 改版）")
    action, hidden = form
    r2 = http.post_form(urllib.parse.urljoin(r.url, action), {**hidden, "username": cfg.user, "password": cfg.password})
    if not http.has_cookie("access_token"):
        if find_login_form(r2.text) is not None:
            raise SmokeError("送出後仍停在登入表單（帳密被拒、帳號被鎖，或有待完成的 required action）")
        raise SmokeError(f"沒拿到 access_token cookie（停在 HTTP {r2.status} {urllib.parse.urlsplit(r2.url).path}）")
    me = http.get(f"{cfg.base_url}/api/v1/auth/me")
    if me.status != 200:
        raise SmokeError(f"登入後 GET /auth/me 回 HTTP {me.status}")
    http.build_commit = me.headers.get("x-build-commit", "").strip()
    return "登入成功，/auth/me 200"


def check_version(cfg: Config, http: Any) -> str:
    observed = getattr(http, "build_commit", "").lower()
    if not cfg.expect_commit:
        return f"未驗證版本（X-Build-Commit：{observed or '無'}）"
    if not observed:
        raise SmokeError("/auth/me 沒有 X-Build-Commit 標頭（沒登入成功，或服務中的映像還不支援）")
    # 標頭是 GIT_COMMIT build-arg（短 SHA），預期值是 label 的完整 SHA；太短的值不採信。
    if len(observed) < 7 or not cfg.expect_commit.lower().startswith(observed):
        raise SmokeError(f"服務中的版本是 {observed}，預期 {cfg.expect_commit[:8]}（新版還沒接手，或滾動更新卡住）")
    return f"服務中的版本是 {observed}"


def check_retrieval(cfg: Config, http: Any) -> str:
    if not http.has_cookie("access_token"):
        raise SmokeError("未登入（login 沒過，無法檢索）")
    query = f"?dept_code={urllib.parse.quote(cfg.dept_code)}" if cfg.dept_code else ""
    r = http.post_json(f"{cfg.base_url}/api/v1/knowledge/retrieval{query}", {"query": cfg.retrieval_query, "top_k": 3})
    if r.status != 200:
        raise SmokeError(f"POST /knowledge/retrieval 回 HTTP {r.status}：{_snippet(r)}")
    body = r.json()
    chunks = body.get("chunks") or []
    if not chunks:
        raise SmokeError("檢索回 200 但沒有任何命中片段（知識庫是空的，或召回壞了）")
    return f"{len(chunks)} 筆命中，total_ms={body.get('total_ms')}"


def _qa_once(cfg: Config, http: Any) -> str:
    payload = {
        "threadId": str(uuid.uuid4()),
        "runId": str(uuid.uuid4()),
        "state": {},
        "messages": [{"id": str(uuid.uuid4()), "role": "user", "content": cfg.qa_question}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    finished = False
    error: str | None = None
    streamed: list[str] = []
    snapshot: dict[str, Any] = {}
    for ev in http.sse(f"{cfg.base_url}/api/v1/citizen-qa/agui", payload, cfg.qa_timeout):
        kind = ev.get("type")
        if kind == "RUN_ERROR":
            error = str(ev.get("message") or ev.get("code") or "RUN_ERROR")
            break
        if kind == "TEXT_MESSAGE_CONTENT":
            streamed.append(str(ev.get("delta") or ""))
        elif kind == "STATE_SNAPSHOT" and isinstance(ev.get("snapshot"), dict):
            snapshot = ev["snapshot"]
        elif kind == "RUN_FINISHED":
            finished = True
            break
    if error is not None:
        raise SmokeError(f"AG-UI RUN_ERROR：{error[:160]}")
    if not finished:
        raise SmokeError("串流結束但沒有 RUN_FINISHED")
    if snapshot.get("answered") is False:
        raise SmokeError("answered=false（後端 fail-closed 的替代訊息，不是真的答案）")
    answer = snapshot.get("answer") if isinstance(snapshot.get("answer"), str) else "".join(streamed)
    if len(answer.strip()) < 10:
        raise SmokeError("RUN_FINISHED 但答案是空的")
    return f"答案 {len(answer.strip())} 字"


def check_qa(cfg: Config, http: Any, sleep: Callable[[float], None] = time.sleep) -> str:
    try:
        return _qa_once(cfg, http)
    except RateLimited as exc:
        sleep(min(exc.retry_after, QA_RATE_LIMIT_MAX_WAIT))
    try:
        return _qa_once(cfg, http)
    except RateLimited as exc:
        raise SmokeError("公民問答連續被 IP 限流（429）") from exc


def run_suite(cfg: Config, http: Any, clock: Callable[[], float] = time.monotonic) -> dict[str, dict[str, Any]]:
    fns: dict[str, Callable[[Config, Any], str]] = {
        "frontend": check_frontend,
        "login": check_login,
        "version": check_version,
        "retrieval": check_retrieval,
        "qa": check_qa,
    }
    results: dict[str, dict[str, Any]] = {}
    for name in CHECKS:
        t0 = clock()
        try:
            detail, ok = fns[name](cfg, http), True
        except SmokeError as exc:
            detail, ok = str(exc), False
        except Exception as exc:  # noqa: BLE001 — 任何非預期例外都是這項檢查失敗，不能讓整個判定中斷
            detail, ok = f"非預期例外 {type(exc).__name__}: {exc}", False
        results[name] = {"ok": ok, "ms": round((clock() - t0) * 1000), "detail": detail}
    results["version"]["strict"] = bool(cfg.expect_commit)
    return results


def run(
    cfg: Config,
    out: Path,
    attempts: int,
    interval: float,
    make_http: Callable[[], Any] = Http,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
) -> int:
    """整套重跑到全過或用完次數；寫進 out 的是最後一輪。"""
    results: dict[str, dict[str, Any]] = {}
    n = 0
    for n in range(1, max(attempts, 1) + 1):
        results = run_suite(cfg, make_http())
        for name, r in results.items():
            log(f"  [{n}] {'✓' if r['ok'] else '✗'} {name:<9} {r['ms']:>6}ms  {r['detail']}")
        if all(r["ok"] for r in results.values()):
            break
        if n < attempts:
            sleep(interval)
    out.write_text(json.dumps({"base_url": cfg.base_url, "attempts": n, "checks": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(r["ok"] for r in results.values()) else 1


def revision_of(git_ref: str, path: str = "apps/overlays/prod/kustomization.yaml") -> str:
    """git_ref 版本的 prod overlay 所引用 backend 映像的完整 revision（OCI label；映像以 digest 釘選，不會變）。"""
    import subprocess

    here = Path(__file__).resolve().parent
    for d in (here, here.parent / "scripts"):  # 工具目錄（兩個檔放一起）或 repo 內（ci/scripts）
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))
    import _app_contract

    shown = subprocess.run(["git", "show", f"{git_ref}:{path}"], capture_output=True, text=True, check=False)
    if shown.returncode != 0:
        raise SmokeError(f"git show {git_ref}:{path} 失敗：{shown.stderr.strip()[:120]}")
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "kustomization.yaml").write_text(shown.stdout, encoding="utf-8")
        try:
            ref = _app_contract.image_ref(tmp)
            rev = _app_contract.image_labels(ref).get(_app_contract.REVISION_LABEL)
        except _app_contract.ContractError as exc:
            raise SmokeError(str(exc)) from exc
    if not rev:
        raise SmokeError(f"{ref} 沒有 label {_app_contract.REVISION_LABEL}")
    return rev


def supports_version(baseline: dict[str, Any]) -> bool:
    """晉升前的映像有 X-Build-Commit 且對得上它自己的 revision：晉升後才能嚴格要求新版出現。"""
    v = (baseline.get("checks") or {}).get("version") or {}
    return bool(v.get("strict") and v.get("ok"))


def verdict(baseline: dict[str, Any], after: dict[str, Any]) -> tuple[int, list[str]]:
    """晉升後失敗的檢查，晉升前也失敗 → 既有故障（回退修不好）；晉升前是過的 → 退步。"""
    lines: list[str] = []
    regressions = preexisting = 0
    for name in CHECKS:
        a = (after.get("checks") or {}).get(name) or {"ok": False, "detail": "（沒有結果）"}
        b = (baseline.get("checks") or {}).get(name) or {"ok": False, "detail": "（沒有結果）"}
        if a["ok"]:
            lines.append(f"✓ {name:<9} 晉升後通過：{a['detail']}")
        elif b["ok"]:
            regressions += 1
            lines.append(f"✗ {name:<9} 退步（晉升前通過）：{a['detail']}")
        else:
            preexisting += 1
            lines.append(f"! {name:<9} 既有故障（晉升前就失敗，回退無益）：{a['detail']}｜晉升前：{b['detail']}")
    if regressions:
        return EXIT_REGRESSION, lines
    return (EXIT_PREEXISTING if preexisting else 0), lines


def config_from_env(base_url: str | None, expect_commit: str = "") -> Config:
    env = os.environ
    return Config(
        base_url=(base_url or env.get("SMOKE_BASE_URL") or read_base_url()).rstrip("/"),
        user=env.get("SMOKE_USER", ""),
        password=env.get("SMOKE_PASSWORD", ""),
        dept_code=env.get("SMOKE_DEPT_CODE", ""),
        retrieval_query=env.get("SMOKE_RETRIEVAL_QUERY") or Config.retrieval_query,
        qa_question=env.get("SMOKE_QA_QUESTION") or Config.qa_question,
        qa_timeout=float(env.get("SMOKE_QA_TIMEOUT") or Config.qa_timeout),
        expect_commit=expect_commit,
    )


# ── selftest：不碰網路、不真的 sleep ─────────────────────────────────────────────

_KC_FORM = """<html><body><form id="kc-form-login" action="https://x/realms/r/login-actions/authenticate?session_code=a&amp;tab_id=b" method="post">
<input id="username" name="username" type="text"/><input id="password" name="password" type="password"/>
<input type="hidden" name="credentialId" value="cid"/></form></body></html>"""


class _Fake:
    """依 (method, path) 回預先寫好的回應；sse 回預先寫好的事件。"""

    def __init__(self, routes: dict[tuple[str, str], Resp], events: list[Any] | None = None, cookie: bool = True) -> None:
        self.routes, self.events, self.cookie, self.calls = routes, events or [], cookie, []

    def _hit(self, method: str, url: str) -> Resp:
        key = (method, urllib.parse.urlsplit(url).path)
        self.calls.append(key)
        return self.routes[key]

    def get(self, url: str) -> Resp:
        return self._hit("GET", url)

    def post_form(self, url: str, fields: dict[str, str]) -> Resp:
        self.last_form = fields
        return self._hit("POST", url)

    def post_json(self, url: str, payload: dict[str, Any]) -> Resp:
        return self._hit("POST", url)

    def sse(self, url: str, payload: dict[str, Any], timeout_s: float) -> Iterator[dict[str, Any]]:
        batch = self.events.pop(0) if isinstance(self.events[0], list) else self.events
        for ev in batch:
            if isinstance(ev, Exception):
                raise ev
            yield ev

    def has_cookie(self, name: str) -> bool:
        return self.cookie


def _r(status: int = 200, body: str = "", url: str = "https://p/x", ctype: str = "text/html") -> Resp:
    return Resp(status, url, {"content-type": ctype}, body.encode())


def _selftest() -> int:
    cfg = Config("https://p", user="u", password="s3cret-pw")

    # 登入表單：action 的 &amp; 還原、隱藏欄位保留、沒有密碼欄位的頁面不算登入表單
    assert find_login_form(_KC_FORM) == ("https://x/realms/r/login-actions/authenticate?session_code=a&tab_id=b", {"credentialId": "cid"})
    assert find_login_form("<form action='/s'><input name='q'/></form>") is None

    ok_routes = {
        ("GET", "/"): _r(),
        ("GET", "/api/v1/auth/sso/login"): _r(body=_KC_FORM, url="https://kc/realms/r/auth"),
        ("POST", "/realms/r/login-actions/authenticate"): _r(body="<html>app</html>"),
        ("GET", "/api/v1/auth/me"): _r(ctype="application/json", body="{}"),
        ("POST", "/api/v1/knowledge/retrieval"): _r(ctype="application/json", body=json.dumps({"chunks": [{"chunk_id": "1"}], "total_ms": 12})),
    }
    # fake 的 sso 登入頁位址在 kc，表單 action 是絕對網址（realms 路徑）
    ok_routes[("POST", "/realms/r/login-actions/authenticate")] = _r(body="<html>app</html>")
    qa_ok = [{"type": "RUN_STARTED"}, {"type": "STATE_SNAPSHOT", "snapshot": {"answered": True, "answer": "事業廢棄物是指事業活動產生的廢棄物。"}}, {"type": "RUN_FINISHED"}]

    res = run_suite(cfg, _Fake(ok_routes, list(qa_ok)))
    assert all(v["ok"] for v in res.values()), res

    # 帳密沒設：login 失敗、retrieval 因為沒登入跟著失敗，且訊息指向設定
    res = run_suite(Config("https://p"), _Fake(ok_routes, list(qa_ok), cookie=False))
    assert not res["login"]["ok"] and "SMOKE_USER" in res["login"]["detail"]
    assert not res["retrieval"]["ok"] and "未登入" in res["retrieval"]["detail"]

    # 送出後仍是登入表單 → 帳密被拒的訊息；密碼不得出現在任何結果裡
    bad = {**ok_routes, ("POST", "/realms/r/login-actions/authenticate"): _r(body=_KC_FORM)}
    res = run_suite(cfg, _Fake(bad, list(qa_ok), cookie=False))
    assert not res["login"]["ok"] and "登入表單" in res["login"]["detail"]
    assert "s3cret-pw" not in json.dumps(res)

    # 檢索 200 但空 → 失敗
    empty = {**ok_routes, ("POST", "/api/v1/knowledge/retrieval"): _r(ctype="application/json", body='{"chunks": []}')}
    assert "沒有任何命中" in run_suite(cfg, _Fake(empty, list(qa_ok)))["retrieval"]["detail"]

    # 問答：RUN_ERROR、answered=false、沒有 RUN_FINISHED、空答案都要失敗；只有串流文字（無快照）也算有答案
    def qa(events: list[Any]) -> str | SmokeError:
        try:
            return check_qa(cfg, _Fake({}, events), sleep=lambda s: None)
        except SmokeError as exc:
            return exc

    assert "RUN_ERROR" in str(qa([{"type": "RUN_ERROR", "message": "upstream timeout"}]))
    assert "fail-closed" in str(qa([{"type": "STATE_SNAPSHOT", "snapshot": {"answered": False, "answer": "x" * 30}}, {"type": "RUN_FINISHED"}]))
    assert "RUN_FINISHED" in str(qa([{"type": "RUN_STARTED"}]))
    assert "空的" in str(qa([{"type": "RUN_FINISHED"}]))
    assert qa([{"type": "TEXT_MESSAGE_CONTENT", "delta": "事業廢棄物是指事業活動"}, {"type": "TEXT_MESSAGE_CONTENT", "delta": "所產生之廢棄物"}, {"type": "RUN_FINISHED"}]) == "答案 18 字"
    # 429：等 Retry-After（上限 70s）後重試一次；再 429 就失敗
    waits: list[float] = []
    assert check_qa(cfg, _Fake({}, [[RateLimited(30)], qa_ok]), sleep=waits.append).startswith("答案")
    assert waits == [30]
    try:
        check_qa(cfg, _Fake({}, [[RateLimited(500)], [RateLimited(5)]]), sleep=waits.append)
    except SmokeError as exc:
        assert "限流" in str(exc) and waits[-1] == QA_RATE_LIMIT_MAX_WAIT
    else:
        raise AssertionError("連續 429 必須失敗")

    # 版本：標頭是短 SHA、預期是完整 SHA，前綴相符才算；沒有標頭、不符、太短都失敗；沒給預期就只觀察不驗
    def with_header(value: str) -> dict[tuple[str, str], Resp]:
        me = Resp(200, "https://p/x", {"content-type": "application/json", "x-build-commit": value}, b"{}")
        return {**ok_routes, ("GET", "/api/v1/auth/me"): me}

    full = "a1b2c3d4" + "e" * 32
    strict_cfg = Config("https://p", user="u", password="s3cret-pw", expect_commit=full)
    res = run_suite(strict_cfg, _Fake(with_header("A1B2C3D4"), list(qa_ok)))
    assert res["version"]["ok"] and res["version"]["strict"] is True, res["version"]
    for header, routes in (("deadbeef", with_header("deadbeef")), ("", ok_routes), ("a1b2c3", with_header("a1b2c3"))):
        res = run_suite(strict_cfg, _Fake(routes, list(qa_ok)))
        assert not res["version"]["ok"], (header, res["version"])
    assert "deadbeef" in run_suite(strict_cfg, _Fake(with_header("deadbeef"), list(qa_ok)))["version"]["detail"]
    res = run_suite(cfg, _Fake(with_header("a1b2c3d4"), list(qa_ok)))
    assert res["version"]["ok"] and res["version"]["strict"] is False and "a1b2c3d4" in res["version"]["detail"]
    # 登入沒過就讀不到標頭：嚴格模式的 version 跟著失敗
    assert not run_suite(strict_cfg, _Fake(ok_routes, list(qa_ok), cookie=False))["version"]["ok"]
    assert supports_version({"checks": {"version": {"ok": True, "strict": True}}})
    assert not supports_version({"checks": {"version": {"ok": True, "strict": False}}})
    assert not supports_version({"checks": {"version": {"ok": False, "strict": True}}})
    assert not supports_version({"checks": {}})

    # 重跑：第一輪失敗、第二輪過 → attempts=2，只在兩輪之間睡一次
    flips = [_Fake({**ok_routes, ("GET", "/"): _r(status=503)}, list(qa_ok)), _Fake(ok_routes, list(qa_ok))]
    slept: list[float] = []
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "r.json"
        assert run(cfg, out, 3, 60, make_http=lambda: flips.pop(0), sleep=slept.append, log=lambda s: None) == 0
        saved = json.loads(out.read_text())
        assert saved["attempts"] == 2 and slept == [60] and "s3cret-pw" not in out.read_text()
        # 用完次數仍失敗 → exit 1，寫的是最後一輪
        always = [_Fake({**ok_routes, ("GET", "/"): _r(status=503)}, list(qa_ok)) for _ in range(2)]
        assert run(cfg, out, 2, 1, make_http=lambda: always.pop(0), sleep=lambda s: None, log=lambda s: None) == 1
        assert json.loads(out.read_text())["checks"]["frontend"]["ok"] is False

        # 對外網址讀自 cluster-domain 的 data.url-prod
        dom = Path(tmp) / "cd.yaml"
        dom.write_text("data:\n  url-prod: https://ai.example.tw/\n  url-staging: https://s\n")
        assert read_base_url(dom) == "https://ai.example.tw"
        dom.write_text("data: {}\n")
        try:
            read_base_url(dom)
        except SmokeError:
            pass
        else:
            raise AssertionError("沒有 url-prod 必須報錯")

    # 判定：退步 10、既有故障 11、全過 0；baseline 缺的項目當作晉升前就失敗（不歸咎於這次發版）
    def block(**oks: bool) -> dict[str, Any]:
        return {"checks": {n: {"ok": oks.get(n, True), "detail": "d"} for n in CHECKS}}

    assert verdict(block(), block())[0] == 0
    assert verdict(block(), block(qa=False))[0] == EXIT_REGRESSION
    assert verdict(block(qa=False), block(qa=False))[0] == EXIT_PREEXISTING
    assert verdict(block(qa=False), block(qa=False, login=False))[0] == EXIT_REGRESSION  # login 退步，qa 是既有的
    assert verdict({"checks": {}}, block(qa=False))[0] == EXIT_PREEXISTING
    assert verdict(block(), {"checks": {}})[0] == EXIT_REGRESSION
    print("[smoke_prod] selftest OK")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--selftest"]:
        return _selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("--out", type=Path, required=True)
    p_run.add_argument("--attempts", type=int, default=1)
    p_run.add_argument("--interval", type=float, default=60)
    p_run.add_argument("--base-url")
    p_run.add_argument("--expect-commit", default="")
    p_rev = sub.add_parser("revision")
    p_rev.add_argument("--git-ref", required=True)
    p_sup = sub.add_parser("supports-version")
    p_sup.add_argument("--baseline", type=Path, required=True)
    p_ver = sub.add_parser("verdict")
    p_ver.add_argument("--baseline", type=Path, required=True)
    p_ver.add_argument("--after", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.cmd == "run":
        cfg = config_from_env(args.base_url, args.expect_commit)
        mode = f"，要求版本 {cfg.expect_commit[:8]}" if cfg.expect_commit else ""
        print(f"smoke test：{cfg.base_url}（最多 {args.attempts} 輪，間隔 {args.interval:.0f}s{mode}）")
        return run(cfg, args.out, args.attempts, args.interval)
    if args.cmd == "revision":
        try:
            print(revision_of(args.git_ref))
        except SmokeError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "supports-version":
        return 0 if supports_version(json.loads(args.baseline.read_text())) else 1
    code, lines = verdict(json.loads(args.baseline.read_text()), json.loads(args.after.read_text()))
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
