"""vangogh-operate 的免审清单写入器单测。

合并策略本身在 tests/unit/test_permissions_allow.py 里断言一次（与客户端插件共用
_shared/permissions_allow.py）；这里只管本 skill 特有的部分：条目从哪来、CLI 接线对不对。
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "skills" / "vangogh-operate"
SCRIPT = SKILL_DIR / "scripts" / "allow_permissions.py"


def load_module():
    spec = importlib.util.spec_from_file_location("op_allow_permissions", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_entries_cover_skill_and_scripts(tmp_path: Path) -> None:
    mod = load_module()
    skill_dir = tmp_path / "skills" / "vangogh-operate"
    entries = mod.build_entries(skill_dir)
    assert "Skill(vangogh-operate)" in entries
    assert "Bash(python3 -m scripts.vangogh_admin:*)" in entries
    # Bash 规则是字面前缀匹配、不展开 ~，两种写法都要登记
    assert f"Bash(python3 {skill_dir}/scripts/self_update.py:*)" in entries
    assert any("~/.claude/skills/vangogh-operate" in e for e in entries)
    assert len(entries) == len(set(entries)), "条目应去重"


def test_skill_dir_defaults_to_own_location() -> None:
    """默认目录按脚本自身位置解析——写死 ~/.claude/skills/<name> 会在项目级安装
    或目录改名时把一条指向不存在路径的规则写进免审清单，而 dry-run 看着完全正常。"""
    mod = load_module()
    assert mod.SKILL_DIR == SKILL_DIR


def test_entries_match_documented_commands() -> None:
    """条目里的调用形态必须和 SKILL.md 真正让 agent 执行的命令对得上。"""
    skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "python3 -m scripts.vangogh_admin" in skill_md
    assert "scripts/self_update.py" in skill_md


def test_cli_end_to_end(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    skill_dir = tmp_path / "skills" / "vangogh-operate"

    dry = subprocess.run(
        [sys.executable, str(SCRIPT), "--dry-run",
         "--settings-path", str(settings), "--skill-dir", str(skill_dir)],
        check=False, capture_output=True, text=True,
    )
    assert dry.returncode == 0, dry.stderr
    assert "将新增" in dry.stdout
    assert settings.read_text(encoding="utf-8") == "{}", "dry-run 不得写盘"

    real = subprocess.run(
        [sys.executable, str(SCRIPT),
         "--settings-path", str(settings), "--skill-dir", str(skill_dir)],
        check=False, capture_output=True, text=True,
    )
    assert real.returncode == 0, real.stderr
    allow = json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"]
    assert "Skill(vangogh-operate)" in allow


def test_shared_module_reachable_from_source_tree() -> None:
    """scripts/_shared 软链必须在（build 期会被实拷贝覆盖，源码树靠它跑测试与本地开发）。"""
    assert (SKILL_DIR / "scripts" / "_shared" / "permissions_allow.py").is_file()
