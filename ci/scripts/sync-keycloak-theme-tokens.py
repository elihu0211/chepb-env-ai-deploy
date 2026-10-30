#!/usr/bin/env python3
"""
Keycloak 登入主題的 design token：從應用發布的 token 契約產生 chepb-tokens.css，並守住 chepb-login.css
不再手抄任何值。

為什麼存在
----------
登入頁以前在自己的 :root 手抄了一份色票、圓角、字型（#111827／#6b7280／#dc2626、8px、
"Noto Sans TC"…），與主 app 的 token 層脫節：前景色是 gray 而不是 slate、危險色對一成淡底只有 4.41:1
（app 是 5.55:1）、焦點環淡了五倍。登入頁是 app 的第一個畫面，兩邊長得不一樣就是設計系統破功。
手填常數描述別處的事實，必然分岔，而且沒有任何測試會變紅——所以不能靠「記得同步」。

契約
----
主 app 的 token 由應用側推導並發布成 frontend/design-tokens.contract.json
（scripts/ci/sync-design-token-contract.py）。本檔只讀契約、不讀任何前端原始碼，也不需要 node_modules：
Tailwind 內建色板已在契約裡。部署倉拆出後，用環境變數 CHEPB_TOKEN_CONTRACT 指向隨前端 release 發布的契約。

做法
----
chepb-login.css 直接寫主 app 的 token 名（var(--foreground)、var(--radius-md)、var(--text-sm)…），
本腳本掃出它實際用到的 token，沿 var() 相依鏈逐字從契約取值，產生 chepb-tokens.css（Keycloak 以
styles= 先載入它）。沒有「清單」要維護：用到哪個就產生哪個；用到契約沒有的 token 名會直接報錯，
不會靜默退回預設。

契約變了、或有人手改 chepb-tokens.css，--check 變紅（CI：run-deploy-gates.sh）；
本機 pre-commit 以 --write 自動重產並 stage（lefthook sync-keycloak-theme-tokens）。

另外守住 chepb-login.css 不得回到手填：色碼、字級／字重／字距／字型、動效時長與曲線、
@media 的寬度斷點（必須等於主 app 的 --breakpoint-*）、!important。確有理由的例外在同一行
寫 `chepb-allow: <理由>`。

用法（從倉庫根）：
  python3 infra/ci/scripts/sync-keycloak-theme-tokens.py              # 檢查（預設，CI 用）
  python3 infra/ci/scripts/sync-keycloak-theme-tokens.py --write      # 重新產生 chepb-tokens.css
  python3 infra/ci/scripts/sync-keycloak-theme-tokens.py --selftest
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from pathlib import Path

from _paths import REPO_ROOT

SCRIPT_NAME = "sync-keycloak-theme-tokens"
SUPPORTED_SCHEMA = 1

THEME_DIR = Path("infra/k8s/apps/components/keycloak-theme/files")
LOGIN_CSS = THEME_DIR / "chepb-login.css"
TOKENS_CSS = THEME_DIR / "chepb-tokens.css"
DEFAULT_CONTRACT = Path("frontend/design-tokens.contract.json")

DECL_RE = re.compile(r"(--[\w-]+)\s*:\s*([^;{}]+?)\s*;")
VAR_RE = re.compile(r"var\(\s*(--[\w-]+)")
PROP_RE = re.compile(r"(?<![\w-])([a-z-]+)\s*:\s*([^;{}]+?)\s*(?:;|(?=\}))")
ALLOW_MARK = "chepb-allow:"

HEADER = """\
/* 本檔由 infra/ci/scripts/sync-keycloak-theme-tokens.py 產生，勿手改。
 *
 * 內容 = chepb-login.css 實際用到的 design token（var(--x)）與其相依鏈，逐字取自應用發布的 token 契約
 * （來源是主 app 的 frontend/src/styles/tokens/{primitive,theme,typography}.css、
 * frontend/src/styles/tailwind.css 與 Tailwind 內建色板）。登入頁因此與 app 同一組色、圓角、字級、動效，
 * 沒有第二份。
 *
 * 要用新的 token：在 chepb-login.css 直接寫 var(--名稱)（名稱必須是主 app 已有的），
 * pre-commit 會重新產生本檔；主 app 的 token 改了也一樣。手改或漏產生，CI 的
 * Keycloak Theme Tokens 檢查會擋下。
 */
"""


def error(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] ERROR: {msg}", file=sys.stderr)


def blank_comments(text: str) -> str:
    """把註解換成等長空白（保留換行），讓位移與行號不變。"""
    return re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S)


def declarations(text: str) -> list[tuple[str, str]]:
    """文字中所有 `--name: value;`，值的空白壓成單一空格（多行值也成一行）。"""
    return [(m.group(1), re.sub(r"\s+", " ", m.group(2))) for m in DECL_RE.finditer(blank_comments(text))]


class Tokens:
    """base：name → (value, 來源標籤)；cond：媒體條件 → name → (value, 來源標籤)。皆保留契約內的順序。"""

    def __init__(
        self,
        items: dict[str, tuple[str, str]] | None = None,
        cond: dict[str, dict[str, tuple[str, str]]] | None = None,
    ) -> None:
        self.items = items or {}
        self.cond = cond or {}


def contract_path(root: Path) -> Path:
    return Path(os.environ.get("CHEPB_TOKEN_CONTRACT") or root / DEFAULT_CONTRACT)


def load_contract(root: Path) -> tuple[Tokens, Tokens, list[str], list[str]]:
    """回傳 (app tokens, 色板 tokens, 來源輸出順序, 錯誤)。找不到或 schema 不支援都是錯誤，不靜默跳過。"""
    path = contract_path(root)
    if not path.is_file():
        return Tokens(), Tokens(), [], [f"找不到 token 契約 {path}（由 scripts/ci/sync-design-token-contract.py 產生）"]
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != SUPPORTED_SCHEMA:
        return Tokens(), Tokens(), [], [f"token 契約 schema_version {data.get('schema_version')} 不是支援的 {SUPPORTED_SCHEMA}"]

    def table(rows: dict[str, list[str]]) -> dict[str, tuple[str, str]]:
        return {name: (value, label) for name, (value, label) in rows.items()}

    app = Tokens(table(data["tokens"]), {c: table(rows) for c, rows in data["conditional"].items()})
    return app, Tokens(table(data["palette"])), list(data["source_order"]), []


def local_and_used(login_css: str) -> tuple[set[str], set[str]]:
    clean = blank_comments(login_css)
    local = {n for n, _ in declarations(clean)}
    used = set(VAR_RE.findall(clean))
    return local, used


Resolved = tuple[dict[str, tuple[str, str]], dict[str, dict[str, tuple[str, str]]]]


def resolve(required: set[str], app: Tokens, palette: Tokens) -> tuple[Resolved, list[str]]:
    """required 的相依閉包（含各媒體條件下的覆寫與它們的相依）。
    回傳 ((name → (value, label), 條件 → name → (value, label)), 錯誤)。"""
    base: dict[str, tuple[str, str]] = {}
    overrides: dict[str, dict[str, tuple[str, str]]] = {}
    errors: list[str] = []
    stack = sorted(required)
    while stack:
        name = stack.pop()
        if name in base:
            continue
        hit = app.items.get(name) or palette.items.get(name)
        if not hit:
            errors.append(
                f"{name}：不是主 app 的 token（也不在 Tailwind 色板／預設主題）。"
                "只能引用主 app 已有的 token；缺 token 就先補進 frontend/src/styles/tokens/，不要在登入頁另造"
            )
            continue
        base[name] = hit
        stack.extend(VAR_RE.findall(hit[0]))
        for cond, bucket in app.cond.items():
            if name in bucket:
                overrides.setdefault(cond, {})[name] = bucket[name]
                stack.extend(VAR_RE.findall(bucket[name][0]))
    return (base, overrides), errors


def render(resolved: Resolved, app: Tokens, palette: Tokens, order: list[str]) -> str:
    """基底 `:root` 依來源順序、來源內順序輸出（每個來源一個標籤區段），其後是各媒體條件的覆寫區塊。"""
    base, overrides = resolved
    rank = {n: i for i, n in enumerate([*palette.items, *app.items])}

    def sections(entries: dict[str, tuple[str, str]], indent: str) -> list[str]:
        out: list[str] = []
        for label in order:
            names = sorted((n for n, (_, lab) in entries.items() if lab == label), key=lambda n: rank.get(n, 0))
            if not names:
                continue
            if out:
                out.append("")
            out.append(f"{indent}/* {label} */")
            out.extend(f"{indent}{n}: {entries[n][0]};" for n in names)
        return out

    lines = [HEADER.rstrip("\n"), ":root {", *sections(base, "  "), "}"]
    for cond in app.cond:  # 來源順序
        if cond in overrides:
            lines += ["", f"@media {cond} {{", "  :root {", *sections(overrides[cond], "    "), "  }", "}"]
    return "\n".join(lines) + "\n"


# ── 登入頁 CSS 的「不得手填」守門 ───────────────────────────────────────────────

COLOR_FN = re.compile(r"\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(")
HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")
NAMED = re.compile(r"(?<![\w-])(?:white|black)(?![\w-])")
TIME = re.compile(r"(?<![\w.-])(?!0m?s\b)(?:\d*\.)?\d+m?s\b")
LITERAL_FONT_PROPS = {"font-size", "font-weight", "letter-spacing", "font-family"}
NEUTRAL = {"inherit", "initial", "unset", "normal", "currentcolor"}


def literal_violations(login_css: str, breakpoints: set[int]) -> list[str]:
    clean = blank_comments(login_css)
    raw_lines = login_css.splitlines()
    problems: list[str] = []

    def line_of(pos: int) -> int:
        return clean.count("\n", 0, pos) + 1

    def allowed(pos: int) -> bool:
        return ALLOW_MARK in raw_lines[line_of(pos) - 1]

    for m in PROP_RE.finditer(clean):
        prop, value = m.group(1), m.group(2)
        if prop.startswith("--") or allowed(m.start()):
            continue
        where = f"chepb-login.css:{line_of(m.start())} `{prop}: {value}`"
        if prop in {"color", "background", "background-color", "border", "border-color", "box-shadow", "outline",
                    "outline-color", "fill", "stroke", "text-shadow", "caret-color", "accent-color"} or "color" in prop:
            if COLOR_FN.search(value) or HEX.search(value) or NAMED.search(value):
                problems.append(f"{where}：色碼不得手填，改用主 app 的 token（var(--foreground)、color-mix(in oklab, var(--primary) 10%, transparent)…）")
        if prop in LITERAL_FONT_PROPS and "var(" not in value and value.lower() not in NEUTRAL:
            problems.append(f"{where}：字型、字級、字重、字距走 var(--font-*)／var(--text-*)／var(--font-weight-*)／var(--tracking-*)")
        if (prop.startswith(("transition", "animation"))) and (TIME.search(value) or "cubic-bezier(" in value):
            problems.append(f"{where}：動效時長與曲線走 var(--motion-*)、var(--motion-ease-*)")
        if "!important" in value:
            problems.append(f"{where}：不用 !important；靠層疊順序與特異度（確有理由在同一行寫 `{ALLOW_MARK} 理由`）")

    for m in re.finditer(r"@media[^{]*", clean):
        if allowed(m.start()):
            continue
        for px in re.findall(r"\(\s*(?:min-|max-)?width\s*(?::|[<>]=?)\s*(\d+(?:\.\d+)?)px\s*\)", m.group()):
            if int(float(px)) not in breakpoints:
                problems.append(
                    f"chepb-login.css:{line_of(m.start())} `{m.group().strip()}`：視窗寬度斷點 {px}px 不是主 app 的 --breakpoint-*（{sorted(breakpoints)}）"
                )
    return problems


def breakpoints_of(app: Tokens) -> set[int]:
    out = set()
    for name, (value, _) in app.items.items():
        if name.startswith("--breakpoint-"):
            m = re.fullmatch(r"(\d+)px", value)
            if m:
                out.add(int(m.group(1)))
    return out


# ── 主流程 ────────────────────────────────────────────────────────────────────


def build(root: Path) -> tuple[str, list[str]]:
    """回傳 (預期的 chepb-tokens.css, 錯誤)。"""
    login_path = root / LOGIN_CSS
    if not login_path.exists():
        return "", [f"找不到 {LOGIN_CSS}"]
    login = login_path.read_text(encoding="utf-8")
    app, palette, order, errors = load_contract(root)
    if errors:
        return "", errors
    local, used = local_and_used(login)
    resolved, rerr = resolve(used - local, app, palette)
    errors = [*rerr, *literal_violations(login, breakpoints_of(app))]
    return render(resolved, app, palette, order), errors


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true", help="重新產生 chepb-tokens.css")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("root", nargs="?", default=str(REPO_ROOT), help="repo 根目錄（預設自動偵測）")
    args = ap.parse_args(argv)
    if args.selftest:
        return selftest()

    root = Path(args.root)
    expected, errors = build(root)
    if errors:
        error(
            "chepb-login.css 與主 app token 契約對不上：\n  - "
            + "\n  - ".join(errors)
            + f"\n修法：python3 infra/ci/scripts/{SCRIPT_NAME}.py --write 然後 commit chepb-tokens.css"
            "\n（主 app 的 token 改了要先 python3 scripts/ci/sync-design-token-contract.py --write 重產契約；"
            "分支 rebase 到別人改過 token 的 main 之後最常見，本機 pre-push 會先擋，不必等 CI）"
        )
        return 1

    path = root / TOKENS_CSS
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    if args.write:
        if current != expected:
            path.write_text(expected, encoding="utf-8")
            print(f"[{SCRIPT_NAME}] 已更新 {TOKENS_CSS}")
        else:
            print(f"[{SCRIPT_NAME}] {TOKENS_CSS} 已是最新")
        return 0

    if current != expected:
        diff = "".join(
            list(difflib.unified_diff(current.splitlines(True), expected.splitlines(True), "目前", "應為", n=1))[:60]
        )
        error(
            f"{TOKENS_CSS} 與 token 契約不一致（手改過，或契約／登入頁用到的 token 變了）。\n"
            f"  修法：python3 infra/ci/scripts/{Path(__file__).name} --write\n{diff}"
        )
        return 1
    print(f"[{SCRIPT_NAME}] OK — {TOKENS_CSS} 與 token 契約一致，登入頁沒有手填值")
    return 0


# ── selftest：守門本身會不會靜默失效 ───────────────────────────────────────────


def selftest() -> int:
    failures: list[str] = []

    def check(cond: bool, what: str) -> None:
        if not cond:
            failures.append(what)

    prim, theme, tw, pal_label = "primitive.css", "theme.css", "tailwind.css", "tailwindcss/theme.css"
    order = [pal_label, prim, theme, tw]
    app = Tokens(
        {
            "--brand-600": ("#006030", prim),
            "--foreground": ("var(--color-slate-900)", theme),
            "--ring": ("var(--primary)", theme),
            "--primary": ("var(--brand-600)", theme),
            "--border": ("var(--color-slate-200)", theme),
            "--unused": ("1", theme),
            "--radius-md": ("8px", tw),
            "--breakpoint-md": ("768px", tw),
        },
        {
            "(prefers-contrast: more)": {
                "--border": ("var(--color-slate-500)", theme),
                "--unused": ("2", theme),
            }
        },
    )
    pal = Tokens(
        {
            "--color-slate-900": ("oklch(20.8% 0.042 265.755)", pal_label),
            "--color-slate-200": ("oklch(92.9% 0.013 255.508)", pal_label),
            "--color-slate-500": ("oklch(55.4% 0.046 257.417)", pal_label),
        }
    )

    (got, over), errs = resolve({"--foreground", "--ring", "--border"}, app, pal)
    check(not errs, f"相依鏈應可解析：{errs}")
    check(
        set(got) == {"--foreground", "--color-slate-900", "--ring", "--primary", "--brand-600", "--border", "--color-slate-200", "--color-slate-500"},
        f"閉包不對（含覆寫的相依 --color-slate-500）：{sorted(got)}",
    )
    check(set(over.get("(prefers-contrast: more)", {})) == {"--border"}, f"只收閉包內 token 的覆寫：{over}")
    check("--unused" in app.items and "--unused" not in got, "閉包外的 token 不輸出")

    _, errs = resolve({"--not-a-token"}, app, pal)
    check(len(errs) == 1 and "不是主 app 的 token" in errs[0], "未知 token 應報錯而不是靜默略過")

    text = render((got, over), app, pal, order)
    check(text.index("--color-slate-900") < text.index("--brand-600") < text.index("--foreground"), "輸出應依來源順序（色板→primitive→theme）")
    check("@media (prefers-contrast: more) {\n  :root {" in text and text.count("--border:") == 2, "覆寫應輸出成 @media 區塊")

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        check(bool(load_contract(root)[3]), "找不到契約必須報錯而不是靜默通過")
        (root / "frontend").mkdir()
        (root / DEFAULT_CONTRACT).write_text('{"schema_version": 99}', encoding="utf-8")
        check(bool(load_contract(root)[3]), "不支援的 schema 版本必須報錯")

    bp = {768}
    bad = ".a { color: #fff; font-size: 14px; transition: color 0.15s; margin: 0 !important; }\n@media (max-width: 700px) { .b { color: var(--foreground); } }"
    check(len(literal_violations(bad, bp)) == 5, f"五種手填都該被抓：{literal_violations(bad, bp)}")
    good = (
        ".a { color: var(--foreground); font-size: var(--text-sm); transition: color var(--motion-fast) var(--motion-ease-standard);"
        " background: color-mix(in oklab, var(--primary) 10%, transparent); }\n@media (width < 768px) { .b { gap: 0; } }"
    )
    check(not literal_violations(good, bp), f"合規寫法不應誤報：{literal_violations(good, bp)}")
    allowed = ".a { transition: background-color 5000s ease-in-out 0s; } /* chepb-allow: autofill hack */"
    check(not literal_violations(allowed, bp), "同行 chepb-allow 應放行")
    check(not literal_violations("#chepb-lang { color: var(--foreground); }", bp), "選擇器裡的 #id 不是色碼")

    if failures:
        error("selftest 失敗：\n  - " + "\n  - ".join(failures))
        return 1
    print(f"[{SCRIPT_NAME}] selftest OK")
    return 0




if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
