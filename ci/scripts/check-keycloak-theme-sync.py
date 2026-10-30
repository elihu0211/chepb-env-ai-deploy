#!/usr/bin/env python3
"""
Keycloak 自訂主題同步守門 — 驗證 .ftl 引用的 chepb-* class 與 msg() key，
在 chepb-login.css / messages_*.properties 裡都有對應定義，且各語系 key 集合互相對等。

根因：2026-08-05 commit 56c1dda6b 把 template.ftl 的 class 名稱與 msg key 換掉，
但沒同步改 CSS／properties，導致登入頁版面全垮、畫面直接印出 "heroSubtitle" 字面 key。
此腳本把這類 .ftl/.css/.properties 三邊同步斷裂擋在 CI，不必等部署到 staging 才被使用者看到。

另外守兩個「清單與實況分岔」的位置：
  - kustomization.yaml 的 configMapGenerator 清單必須等於 files/ 目錄的實際內容。漏列的檔案不會進
    ConfigMap，theme-init 的 `cp /cm-theme/*.ext` 也就複製不到——頁面載入少一支 CSS／JS 卻沒有任何報錯。
  - theme.properties 不得手寫 themeVersion。資源網址的快取戳記由 statefulset 的 theme-init 依實際供應的
    css／js 內容推導；手寫的版本號是「改了檔案要記得遞增」的人工契約，忘了遞增使用者就會拿到 30 天內的舊樣式。

  - messages 的每個 key 都要有人用：被 ftl 的 msg() 呼叫，或是 Keycloak 核心回傳的訊息（key 以 Message 結尾，
    如 invalidUserMessage），或在下方 CORE_KEYS 列明理由。沒人用的 key 是改版後留下的死字串：
    翻譯者與審查者仍要維護它，卻永遠不會被看見（2026-10 一次清出，含整組已不存在的 appSheet*）。

色票、字級、動效等「不得手填」的守門在 infra/ci/scripts/sync-keycloak-theme-tokens.py。

用法：python3 infra/ci/scripts/check-keycloak-theme-sync.py [repo_root]
"""

import re
import sys
from pathlib import Path

from _paths import REPO_ROOT

REPO = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT
THEME_COMPONENT = REPO / "infra/k8s/apps/components/keycloak-theme"
THEME_DIR = THEME_COMPONENT / "files"
CSS_FILE = THEME_DIR / "chepb-login.css"
# 不被 ftl 呼叫、也不以 Message 結尾，但確實有人用的 key。只准在這裡加，並寫明誰在用。
CORE_KEYS = {
    "username": "覆寫上游的 key（user profile 顯示名稱 ${username} 等上游畫面會用），統一用詞「帳號」",
    "usernameOrEmail": "同上",
}
KUSTOMIZATION_FILE_RE = re.compile(r"^\s*-\s*files/(\S+)\s*$", re.MULTILINE)

CLASS_ATTR_RE = re.compile(r'class="([^"]*)"')
MSG_CALL_RE = re.compile(r'msg\(\s*"([A-Za-z0-9_.]+)"')
CSS_CLASS_RE = re.compile(r"\.(-?[A-Za-z_][A-Za-z0-9_-]*)")
PROPERTIES_KEY_RE = re.compile(r"^([A-Za-z0-9_.]+)\s*=", re.MULTILINE)


def literal_class_tokens(raw: str):
    """class="chepb-x<#if y?has_content> ${y}</#if>" 這類含 FTL 表達式的屬性值，
    只驗證不含 ${...} 的純字面 token；FTL 標籤（含黏在同一個空白片段裡、無前導
    空格的 </#if> 之類）一律從第一個 "<" 截斷，動態片段無法靜態檢查故略過。"""
    for token in raw.split():
        token = token.split("<", 1)[0]
        if not token or "${" in token:
            continue
        yield token


def collect_ftl_usage() -> tuple[set[str], set[str]]:
    classes: set[str] = set()
    msg_keys: set[str] = set()
    for ftl in sorted(THEME_DIR.glob("*.ftl")):
        text = ftl.read_text(encoding="utf-8")
        for m in CLASS_ATTR_RE.finditer(text):
            classes.update(literal_class_tokens(m.group(1)))
        for m in MSG_CALL_RE.finditer(text):
            msg_keys.add(m.group(1))
    return classes, msg_keys


def collect_css_classes() -> set[str]:
    if not CSS_FILE.exists():
        sys.exit(f"[check-keycloak-theme-sync] ERROR: {CSS_FILE} does not exist")
    return set(CSS_CLASS_RE.findall(CSS_FILE.read_text(encoding="utf-8")))


def collect_properties_keys() -> dict[str, set[str]]:
    per_file = {}
    for props in sorted(THEME_DIR.glob("messages_*.properties")):
        per_file[props.name] = set(PROPERTIES_KEY_RE.findall(props.read_text(encoding="utf-8")))
    if not per_file:
        sys.exit(f"[check-keycloak-theme-sync] ERROR: no messages_*.properties found under {THEME_DIR}")
    return per_file


def check_kustomization_lists_every_file() -> list[str]:
    listed = set(KUSTOMIZATION_FILE_RE.findall((THEME_COMPONENT / "kustomization.yaml").read_text(encoding="utf-8")))
    on_disk = {p.name for p in THEME_DIR.iterdir() if p.is_file()}
    errors = []
    if on_disk - listed:
        errors.append(
            "files/ 有但 kustomization.yaml 沒列的檔案（不會進 ConfigMap）:\n  - " + "\n  - ".join(sorted(on_disk - listed))
        )
    if listed - on_disk:
        errors.append("kustomization.yaml 列了但 files/ 沒有的檔案:\n  - " + "\n  - ".join(sorted(listed - on_disk)))
    return errors


def check_theme_properties() -> list[str]:
    text = (THEME_DIR / "theme.properties").read_text(encoding="utf-8")
    errors = []
    if re.search(r"^\s*themeVersion\s*=", text, re.MULTILINE):
        errors.append(
            "theme.properties 不得手寫 themeVersion：它由 statefulset 的 theme-init 依 css／js 內容推導（見該處註解）"
        )
    for key in ("styles", "scripts"):
        m = re.search(rf"^{key}\s*=(.*)$", text, re.MULTILINE)
        for entry in (m.group(1).split() if m else []):
            if not (THEME_DIR / Path(entry).name).exists():
                errors.append(f"theme.properties 的 {key}={entry} 在 files/ 找不到 {Path(entry).name}")
    return errors


def main() -> None:
    used_classes, used_msg_keys = collect_ftl_usage()
    css_classes = collect_css_classes()
    props_keys_by_file = collect_properties_keys()
    all_props_keys: set[str] = set().union(*props_keys_by_file.values())

    errors = [*check_kustomization_lists_every_file(), *check_theme_properties()]

    missing_css = sorted(c for c in used_classes if c.startswith("chepb-") and c not in css_classes)
    if missing_css:
        errors.append(
            ".ftl 引用了以下 chepb-* class，但 chepb-login.css 找不到對應樣式規則:\n  - " + "\n  - ".join(missing_css)
        )

    unused = sorted(
        k for k in all_props_keys if k not in used_msg_keys and not k.endswith("Message") and k not in CORE_KEYS
    )
    if unused:
        errors.append(
            "messages 有但沒人用的 key（ftl 沒呼叫、也不是 Keycloak 核心訊息）:\n  - "
            + "\n  - ".join(unused)
            + "\n  刪掉；若是核心用的 key 就列進 CORE_KEYS 並寫明理由"
        )

    missing_msg = sorted(k for k in used_msg_keys if k not in all_props_keys)
    if missing_msg:
        errors.append(
            ".ftl 呼叫了以下 msg() key，但任何 messages_*.properties 都找不到:\n  - " + "\n  - ".join(missing_msg)
        )

    # 各語系檔案彼此的 key 集合也要對等，避免只改 zh-TW 漏掉 en（或反過來）
    names = sorted(props_keys_by_file)
    base_name = names[0]
    base_keys = props_keys_by_file[base_name]
    for other_name in names[1:]:
        other_keys = props_keys_by_file[other_name]
        only_in_base = sorted(base_keys - other_keys)
        only_in_other = sorted(other_keys - base_keys)
        if only_in_base:
            errors.append(f"{base_name} 有但 {other_name} 缺少的 key:\n  - " + "\n  - ".join(only_in_base))
        if only_in_other:
            errors.append(f"{other_name} 有但 {base_name} 缺少的 key:\n  - " + "\n  - ".join(only_in_other))

    if errors:
        print("[check-keycloak-theme-sync] FAIL\n")
        print("\n\n".join(errors))
        sys.exit(1)

    print(
        f"[check-keycloak-theme-sync] OK — {len(used_classes)} class / "
        f"{len(used_msg_keys)} msg key 全部同步一致（{len(names)} 語系）"
    )


if __name__ == "__main__":
    main()
