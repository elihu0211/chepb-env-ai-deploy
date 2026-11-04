#!/usr/bin/env python3
"""把清單樹（_paths.MANIFEST_DIRS）底下每一份 PrometheusRule CR 的 `.spec` 抽成 promtool 讀得懂的規則檔。

promtool 只認頂層 `groups:` 的純規則檔，不認 PrometheusRule CR。這支把 CR 攤平
輸出到 OUT_DIR/<原檔名>，並把 tests/prometheus-rules/*.test.yaml 一起複製過去
（測試檔的 `rule_files:` 以原檔名引用規則檔）。之後由
tests/prometheus-rules/run.sh 對整個目錄跑 `promtool check rules` 與
`promtool test rules`——本機與 CI（validate-kustomize 產出 artifact、promtool-rules
job 消費）走同一支抽取邏輯。

為什麼掃整棵清單樹而不是固定一個 rules/ 目錄
------------------------------------------------
!1906 最初的 run.sh 只掃 apps/base/alerts/，而
apps/overlays/staging/observability/prometheus-rules.yaml 就在那之外，
從來沒被 `promtool check rules` 看過。寫死目錄等於新規則檔放到別處就靜默脫離閘門。

刻意會失敗的情況（不要改成略過）
------------------------------
* 一份 PrometheusRule 都沒找到：守門變成恆真，比沒有守門更糟。
* 兩個不同路徑的規則檔同名：輸出會互相覆蓋，其中一份靜默沒被驗。
* 含 `kind: PrometheusRule` 字樣的檔案 YAML 解析失敗：不能當成「不是規則檔」略過。

用法：
  python3 ci/scripts/extract-prometheus-rules.py OUT_DIR
  python3 ci/scripts/extract-prometheus-rules.py --selftest
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from _paths import MANIFEST_DIRS, REPO_ROOT  # noqa: E402

TESTS_DIR = Path("tests/prometheus-rules")


def discover(root: Path, subdirs: tuple[Path, ...] = (Path("."),)) -> dict[str, tuple[Path, list[dict]]]:
    """回傳 {輸出檔名: (來源路徑, groups)}；同名衝突與解析失敗直接拋錯。"""
    found: dict[str, tuple[Path, list[dict]]] = {}
    for path in [p for d in subdirs for p in sorted((root / d).rglob("*.yaml"))]:
        text = path.read_text(encoding="utf-8")
        if "PrometheusRule" not in text:
            continue
        try:
            docs = [d for d in yaml.safe_load_all(text) if isinstance(d, dict)]
        except yaml.YAMLError as exc:
            raise SystemExit(f"[extract-prometheus-rules] ERROR: {path} 解析失敗：{exc}") from exc
        groups: list[dict] = []
        for doc in docs:
            if doc.get("kind") == "PrometheusRule":
                groups.extend((doc.get("spec") or {}).get("groups") or [])
        if not any(d.get("kind") == "PrometheusRule" for d in docs):
            continue
        if path.name in found:
            raise SystemExit(
                f"[extract-prometheus-rules] ERROR: {found[path.name][0]} 與 {path} 同名，"
                "輸出會互相覆蓋。請改其中一個檔名。"
            )
        found[path.name] = (path, groups)
    if not found:
        raise SystemExit(f"[extract-prometheus-rules] ERROR: {root} 底下找不到任何 PrometheusRule。")
    return found


def extract(root: Path, tests_dir: Path, out: Path, subdirs: tuple[Path, ...] = (Path("."),)) -> int:
    out.mkdir(parents=True, exist_ok=True)
    found = discover(root, subdirs)
    for name, (src, groups) in found.items():
        (out / name).write_text(
            yaml.safe_dump({"groups": groups}, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        shown = src.relative_to(REPO_ROOT) if src.is_relative_to(REPO_ROOT) else src
        print(f"[extract-prometheus-rules] {shown} → {name}（{len(groups)} groups）")
    tests = sorted(tests_dir.glob("*.test.yaml"))
    for t in tests:
        if t.name in found:
            raise SystemExit(f"[extract-prometheus-rules] ERROR: 測試檔 {t} 與規則檔同名。")
        shutil.copy2(t, out / t.name)
    print(f"[extract-prometheus-rules] {len(found)} 份規則檔、{len(tests)} 份測試檔 → {out}")
    return 0


def _selftest() -> int:
    rule = "apiVersion: monitoring.coreos.com/v1\nkind: PrometheusRule\nmetadata: {name: x}\n" \
           "spec:\n  groups:\n    - name: g\n      rules: []\n"
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)

        # 多文件 YAML、非 PrometheusRule 文件略過、只提到字樣的檔案（AppProject 白名單）略過。
        (base / "a").mkdir()
        (base / "a" / "rules.yaml").write_text("kind: ConfigMap\n---\n" + rule)
        (base / "a" / "appproject.yaml").write_text("kind: AppProject\nspec: {kinds: [PrometheusRule]}\n")
        found = discover(base)
        assert set(found) == {"rules.yaml"}, found
        assert found["rules.yaml"][1] == [{"name": "g", "rules": []}], found

        # 同名衝突要擋。
        (base / "b").mkdir()
        (base / "b" / "rules.yaml").write_text(rule)
        try:
            discover(base)
        except SystemExit as exc:
            assert "同名" in str(exc), exc
        else:
            raise AssertionError("同名規則檔應該失敗")

        # 一份都沒有要擋（恆真守門）。
        (base / "empty").mkdir()
        try:
            discover(base / "empty")
        except SystemExit as exc:
            assert "找不到" in str(exc), exc
        else:
            raise AssertionError("找不到任何 PrometheusRule 應該失敗")

        # 帶 PrometheusRule 字樣卻解析失敗，不能略過。
        (base / "c").mkdir()
        (base / "c" / "broken.yaml").write_text("kind: PrometheusRule\nspec: [unclosed\n")
        try:
            discover(base / "c")
        except SystemExit as exc:
            assert "解析失敗" in str(exc), exc
        else:
            raise AssertionError("解析失敗應該報錯")

    print("[extract-prometheus-rules] selftest OK")
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args == ["--selftest"]:
        return _selftest()
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    return extract(REPO_ROOT, REPO_ROOT / TESTS_DIR, Path(args[0]), MANIFEST_DIRS)


if __name__ == "__main__":
    sys.exit(main())
