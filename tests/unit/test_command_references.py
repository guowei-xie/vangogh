"""文档、脚本、提示词里提到的 Claude Code 命令都必须真实存在，且写成 ``/vangogh:<命令>``。

插件命令的调用形式是 ``/插件名:命令名``。写成 ``/vangogh token-set`` 或
``/vangogh role status`` 的话，用户照抄会得到「未知命令」。历史记录（CHANGELOG、
旧测试报告）保持原样，不在检查范围内。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMANDS = {p.stem for p in (REPO_ROOT / "plugins/claude-code/vangogh/commands").glob("*.md")}
SUFFIXES = {".md", ".sh", ".py", ".ps1", ".ts", ".vue", ".json"}
HISTORICAL = ("CHANGELOG.md", "docs/test-report-")


def _tracked_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout
    return [
        REPO_ROOT / f for f in out.splitlines()
        if Path(f).suffix in SUFFIXES and not f.startswith(HISTORICAL) and "static/download" not in f
        and (REPO_ROOT / f).is_file()
    ]


def test_referenced_commands_exist() -> None:
    assert COMMANDS, "未找到任何命令文件"
    bad = []
    for path in _tracked_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"/vangogh:([a-z][a-z-]*)", text):
            if m.group(1) not in COMMANDS:
                bad.append(f"{path.relative_to(REPO_ROOT)}: /vangogh:{m.group(1)}")
    assert not bad, "引用了不存在的命令：\n" + "\n".join(bad)


def test_no_space_separated_command_form() -> None:
    first_words = {c.split("-")[0] for c in COMMANDS}
    pattern = re.compile(r"/vangogh ([a-z]+)")
    bad = []
    for path in _tracked_files():
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for m in pattern.finditer(text):
            if m.group(1) in first_words:
                bad.append(f"{path.relative_to(REPO_ROOT)}: {m.group(0)}")
    assert not bad, "命令要写成 /vangogh:<命令>：\n" + "\n".join(bad)
