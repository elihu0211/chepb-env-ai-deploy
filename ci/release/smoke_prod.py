#!/usr/bin/env python3
"""prod 晉升後的 smoke test 與「要不要回退」的判定（docs/promote-prod.md「晉升後 smoke test 與自動回退」）。

CI 在 pull 模式下沒有叢集存取，所以只從公網打 prod 的對外網址（components/cluster-domain 的 url-prod），做這幾件事：
  frontend   GET /                                  前端靜態站回 200
  qa         POST /api/v1/citizen-qa/agui            公開端點一次問答，AG-UI 串流要 RUN_FINISHED 且有答案
只驗公開端點：沒有專用的 prod 測試帳號（docs/decisions.md D20），所以不登入、不驗檢索。
`/api/v1/health` 經公網一律 404（apps/overlays/prod/gateway/httproute-api.yaml：它會洩露 commit 與依賴狀態）。

驗之前要先確定測到的是新版（D41）：GET /-/release/<版本> 只在那一版換好之後回 204，之前與問錯版本都落到前端，
回 200 的首頁。它只回答「這個發布版本換好了沒」，不說後端的 commit 或依賴狀態。

回退只在「退步」時觸發：同一項檢查在晉升前（baseline）通過、晉升後失敗。晉升前就失敗的（LLM 上游被封鎖……）
回退也修不好，不回退，只回報。網域解析不到代表請求沒送到 prod，算未驗證，不算退步。

用法（設定一律走環境變數）：
  smoke_prod.py wait-release --release vX.Y.Z [--timeout S] [--interval S] [--base-url URL]
                                                         等到那一版換好 exit 0；逾時 12
  smoke_prod.py run --out FILE [--attempts N] [--interval S] [--base-url URL]
                                                         全過 exit 0，否則 1；結果都寫進 FILE
  smoke_prod.py verdict --baseline FILE --after FILE     全過 0；有退步 10；只有晉升前就有的失敗 11；網域解析不到 13
  smoke_prod.py --selftest
環境變數：SMOKE_QA_QUESTION、SMOKE_QA_TIMEOUT（秒）、SMOKE_BASE_URL（覆寫網址）。
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# 公民問答端點擋空白與 curl／python-requests 這類通用工具的 User-Agent（qa_router._citizen_qa_rate_limit），
# 這裡用自己的名稱，prod 的日誌也找得到這些請求。
USER_AGENT = "chepb-release-smoke/1.0"
DOMAIN_FILE = "components/cluster-domain/cluster-domain.yaml"
CHECKS = ("frontend", "qa")
RELEASE_PATH = "/-/release/"  # 與 apps/overlays/prod/gateway/httproute-release.yaml 相同，check-release-signal.py 比對
EXIT_REGRESSION = 10
EXIT_PREEXISTING = 11
EXIT_NOT_RELEASED = 12
EXIT_UNVERIFIED = 13
QA_RATE_LIMIT_MAX_WAIT = 70  # 公民問答的 IP 限流是每分鐘 10 次；429 最多等這麼久再試一次


class SmokeError(RuntimeError):
    """檢查沒過；訊息就是回報給人看的原因。"""


class Unresolved(SmokeError):
    """網域解析不到：請求沒送到 prod，結果不能用來判斷好壞。"""


def _unreachable(method: str, url: str, exc: Exception) -> SmokeError:
    dns = isinstance(getattr(exc, "reason", None), socket.gaierror)
    return (Unresolved if dns else SmokeError)(f"{method} {urllib.parse.urlsplit(url).path} 連不上：{exc}")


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



class Http:
    """最小 HTTP 客戶端（stdlib）。"""

    def __init__(self, timeout: float = 30.0) -> None:
        self._opener = urllib.request.build_opener()
        self.timeout = timeout

    def _open(self, method: str, url: str, data: bytes | None, headers: dict[str, str], timeout: float) -> Resp:
        req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": USER_AGENT, **headers})
        try:
            with self._opener.open(req, timeout=timeout) as r:
                return Resp(r.status, r.geturl(), {k.lower(): v for k, v in r.headers.items()}, r.read())
        except urllib.error.HTTPError as exc:
            return Resp(exc.code, exc.geturl() or url, {k.lower(): v for k, v in exc.headers.items()}, exc.read())
        except (urllib.error.URLError, OSError) as exc:
            raise _unreachable(method, url, exc) from exc

    def get(self, url: str) -> Resp:
        return self._open("GET", url, None, {}, self.timeout)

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
            raise _unreachable("POST", url, exc) from exc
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


@dataclass
class Config:
    base_url: str
    qa_question: str = "事業廢棄物是什麼？"
    qa_timeout: float = 150.0


def read_base_url(domain_file: str | Path = DOMAIN_FILE) -> str:
    """對外網址的唯一來源是 cluster-domain 的 url-prod，這裡不再手寫一份。"""
    import yaml

    data = (yaml.safe_load(Path(domain_file).read_text(encoding="utf-8")) or {}).get("data") or {}
    url = data.get("url-prod")
    if not url:
        raise SmokeError(f"{domain_file} 沒有 data.url-prod")
    return str(url).rstrip("/")


def check_frontend(cfg: Config, http: Any) -> str:
    r = http.get(f"{cfg.base_url}/")
    if r.status != 200:
        raise SmokeError(f"GET / 回 HTTP {r.status}")
    if "text/html" not in r.headers.get("content-type", ""):
        raise SmokeError(f"GET / 的 content-type 不是 html：{r.headers.get('content-type')}")
    return "200 html"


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
        "qa": check_qa,
    }
    results: dict[str, dict[str, Any]] = {}
    for name in CHECKS:
        t0 = clock()
        unresolved = False
        try:
            detail, ok = fns[name](cfg, http), True
        except SmokeError as exc:
            detail, ok = str(exc), False
            unresolved = isinstance(exc, Unresolved)
        except Exception as exc:  # noqa: BLE001 — 任何非預期例外都是這項檢查失敗，不能讓整個判定中斷
            detail, ok = f"非預期例外 {type(exc).__name__}: {exc}", False
        results[name] = {"ok": ok, "ms": round((clock() - t0) * 1000), "detail": detail, "unresolved": unresolved}
    return results


def wait_release(
    cfg: Config,
    release: str,
    timeout: float,
    interval: float,
    http: Any,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    log: Callable[[str], None] = print,
) -> int:
    """等到 prod 公布 release 已換好。只認 204：前端對任何路徑都回 200 的首頁，不能當成有。"""
    start = clock()
    last = ""
    while True:
        try:
            seen = f"HTTP {http.get(f'{cfg.base_url}{RELEASE_PATH}{release}').status}"
        except SmokeError as exc:
            seen = str(exc)
        waited = clock() - start
        if seen == "HTTP 204":
            log(f"  {release} 已換好（等了 {waited:.0f}s）")
            return 0
        if seen != last:
            log(f"  {release} 還沒換好（{waited:.0f}s：{seen}）")
            last = seen
        if waited >= timeout:
            log(f"  等了 {waited:.0f}s，{release} 仍沒換好")
            return EXIT_NOT_RELEASED
        sleep(min(interval, timeout - waited))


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


def verdict(baseline: dict[str, Any], after: dict[str, Any]) -> tuple[int, list[str]]:
    """晉升後失敗的檢查，晉升前也失敗 → 既有故障（回退修不好）；晉升前是過的 → 退步。"""
    lines: list[str] = []
    regressions = preexisting = unverified = 0
    for name in CHECKS:
        a = (after.get("checks") or {}).get(name) or {"ok": False, "detail": "（沒有結果）"}
        b = (baseline.get("checks") or {}).get(name) or {"ok": False, "detail": "（沒有結果）"}
        if a["ok"]:
            lines.append(f"✓ {name:<9} 晉升後通過：{a['detail']}")
        elif a.get("unresolved"):
            unverified += 1
            lines.append(f"? {name:<9} 未驗證（網域解析不到，沒打到 prod）：{a['detail']}")
        elif b["ok"]:
            regressions += 1
            lines.append(f"✗ {name:<9} 退步（晉升前通過）：{a['detail']}")
        else:
            preexisting += 1
            lines.append(f"! {name:<9} 既有故障（晉升前就失敗，回退無益）：{a['detail']}｜晉升前：{b['detail']}")
    if regressions:
        return EXIT_REGRESSION, lines
    if unverified:
        return EXIT_UNVERIFIED, lines
    return (EXIT_PREEXISTING if preexisting else 0), lines


def config_from_env(base_url: str | None) -> Config:
    env = os.environ
    return Config(
        base_url=(base_url or env.get("SMOKE_BASE_URL") or read_base_url()).rstrip("/"),
        qa_question=env.get("SMOKE_QA_QUESTION") or Config.qa_question,
        qa_timeout=float(env.get("SMOKE_QA_TIMEOUT") or Config.qa_timeout),
    )


# ── selftest：不碰網路、不真的 sleep ─────────────────────────────────────────────


class _Fake:
    """GET 依路徑回預先寫好的回應；sse 回預先寫好的事件（巢狀 list ＝ 每次呼叫各用一批）。"""

    def __init__(self, routes: dict[str, Resp], events: list[Any] | None = None) -> None:
        self.routes, self.events = routes, events or []

    def get(self, url: str) -> Resp:
        return self.routes[urllib.parse.urlsplit(url).path]

    def sse(self, url: str, payload: dict[str, Any], timeout_s: float) -> Iterator[dict[str, Any]]:
        batch = self.events.pop(0) if isinstance(self.events[0], list) else self.events
        for ev in batch:
            if isinstance(ev, Exception):
                raise ev
            yield ev


def _r(status: int = 200, ctype: str = "text/html") -> Resp:
    return Resp(status, "https://p/x", {"content-type": ctype}, b"")


def _selftest() -> int:
    cfg = Config("https://p")
    ok_routes = {"/": _r()}
    qa_ok = [{"type": "RUN_STARTED"}, {"type": "STATE_SNAPSHOT", "snapshot": {"answered": True, "answer": "事業廢棄物是指事業活動產生的廢棄物。"}}, {"type": "RUN_FINISHED"}]

    res = run_suite(cfg, _Fake(ok_routes, list(qa_ok)))
    assert list(res) == ["frontend", "qa"] and all(v["ok"] for v in res.values()), res

    # 前端：非 200、content-type 不是 html 都失敗
    assert not run_suite(cfg, _Fake({"/": _r(status=503)}, list(qa_ok)))["frontend"]["ok"]
    assert "content-type" in run_suite(cfg, _Fake({"/": _r(ctype="application/json")}, list(qa_ok)))["frontend"]["detail"]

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

    # 等新版：首頁的 200、閘道錯誤與連不上都不算換好，只認 204；逾時回 12，不會無限等
    class _Release:
        def __init__(self, *answers: int | Exception) -> None:
            self.answers, self.urls = list(answers), []

        def get(self, url: str) -> Resp:
            self.urls.append(url)
            a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
            if isinstance(a, Exception):
                raise a
            return _r(status=a)

    now = [0.0]

    def tick(s: float) -> None:
        now[0] += s

    def wait(http: _Release, timeout: float) -> int:
        now[0] = 0.0
        return wait_release(cfg, "v1.2.0", timeout, 30, http, sleep=tick, clock=lambda: now[0], log=lambda s: None)

    rel = _Release(200, SmokeError("連不上"), 503, 204)
    assert wait(rel, 3600) == 0 and now[0] == 90 and set(rel.urls) == {"https://p/-/release/v1.2.0"}
    assert wait(_Release(200), 100) == EXIT_NOT_RELEASED and now[0] == 100
    assert wait(_Release(204), 0) == 0  # 逾時設 0 仍問一次

    # 重跑：第一輪失敗、第二輪過 → attempts=2，只在兩輪之間睡一次
    flips = [_Fake({"/": _r(status=503)}, list(qa_ok)), _Fake(ok_routes, list(qa_ok))]
    slept: list[float] = []
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "r.json"
        assert run(cfg, out, 3, 60, make_http=lambda: flips.pop(0), sleep=slept.append, log=lambda s: None) == 0
        assert json.loads(out.read_text())["attempts"] == 2 and slept == [60]
        # 用完次數仍失敗 → exit 1，寫的是最後一輪
        always = [_Fake({"/": _r(status=503)}, list(qa_ok)) for _ in range(2)]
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
    assert verdict(block(qa=False), block(qa=False, frontend=False))[0] == EXIT_REGRESSION  # frontend 退步，qa 是既有的
    assert verdict({"checks": {}}, block(qa=False))[0] == EXIT_PREEXISTING
    assert verdict(block(), {"checks": {}})[0] == EXIT_REGRESSION
    # 網域解析不到＝沒打到 prod，不能算退步（回退修不好 DNS，還會退掉好的版本）
    def dns(*_: Any, **__: Any) -> Any:
        raise urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided"))

    real = Http()
    real._opener.open = dns  # type: ignore[method-assign]
    lost = run_suite(cfg, real)
    assert verdict(block(), {"checks": lost})[0] == EXIT_UNVERIFIED, lost

    # 連線被拒是真的打不通，仍算退步
    def refused(*_: Any, **__: Any) -> Any:
        raise urllib.error.URLError(ConnectionRefusedError(61, "refused"))

    real._opener.open = refused  # type: ignore[method-assign]
    assert verdict(block(), {"checks": run_suite(cfg, real)})[0] == EXIT_REGRESSION
    # 一項解析不到、另一項真的壞了：退步優先
    mixed = {"checks": {"frontend": lost["frontend"], "qa": {"ok": False, "detail": "d"}}}
    assert verdict(block(), mixed)[0] == EXIT_REGRESSION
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
    p_rel = sub.add_parser("wait-release")
    p_rel.add_argument("--release", required=True)
    p_rel.add_argument("--timeout", type=float, default=0)
    p_rel.add_argument("--interval", type=float, default=30)
    p_rel.add_argument("--base-url")
    p_ver = sub.add_parser("verdict")
    p_ver.add_argument("--baseline", type=Path, required=True)
    p_ver.add_argument("--after", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.cmd == "run":
        cfg = config_from_env(args.base_url)
        print(f"smoke test：{cfg.base_url}（最多 {args.attempts} 輪，間隔 {args.interval:.0f}s）")
        return run(cfg, args.out, args.attempts, args.interval)
    if args.cmd == "wait-release":
        return wait_release(config_from_env(args.base_url), args.release, args.timeout, args.interval, Http())
    code, lines = verdict(json.loads(args.baseline.read_text()), json.loads(args.after.read_text()))
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
