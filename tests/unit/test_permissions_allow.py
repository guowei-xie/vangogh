"""_shared/permissions_allow.py 单测：免审清单（permissions.allow）的合并策略。

这份策略由客户端插件（render_mcp_config.py --target allow-permissions）与运营 skill
（scripts/allow_permissions.py）共用，所以契约只在这里断言一次：

- 只追加、不删改用户已有的任何规则（含 deny 等其它权限字段与无关顶层项）；
- 幂等，重复执行不写重复条目；
- dry_run 绝不写盘（两份安装说明靠它把条目先给用户过目）；
- permissions / permissions.allow 结构异常时拒绝覆盖，不写半成品。
"""
from __future__ import annotations

import importlib.util
import json
import os
import stat
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE = REPO_ROOT / "plugins" / "_shared" / "permissions_allow.py"
TAG = "[test]"


def load_module():
    spec = importlib.util.spec_from_file_location("permissions_allow", MODULE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dedup_preserves_order() -> None:
    mod = load_module()
    assert mod.dedup(["b", "a", "b", "c", "a"]) == ["b", "a", "c"]


def test_merge_appends_only(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({
            "theme": "dark",
            "permissions": {"allow": ["Bash(git status:*)", "mcp__vangogh"], "deny": ["Read(/etc/**)"]},
        }),
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(settings, 0o644)

    added, existing = mod.merge_allow(settings, ["mcp__vangogh", "Skill(vangogh:ask)"], tag=TAG)
    assert added == ["Skill(vangogh:ask)"]
    assert existing == ["mcp__vangogh"]

    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["theme"] == "dark", "必须保留无关项"
    assert data["permissions"]["deny"] == ["Read(/etc/**)"], "必须保留 deny 等其它权限字段"
    assert data["permissions"]["allow"] == [
        "Bash(git status:*)", "mcp__vangogh", "Skill(vangogh:ask)",
    ], "只追加缺失项，既有条目原样保留且保序"
    # 不含密钥 → 不应把 settings.json 收成 0600
    if os.name == "posix":
        assert stat.S_IMODE(settings.stat().st_mode) == 0o644


def test_merge_idempotent_and_backs_up(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    entries = ["mcp__vangogh", "Skill(vangogh:ask)"]

    mod.merge_allow(settings, entries, tag=TAG)
    first = settings.read_text(encoding="utf-8")
    added, existing = mod.merge_allow(settings, entries, tag=TAG)
    assert added == [] and existing == entries
    assert settings.read_text(encoding="utf-8") == first, "幂等：第二次不应改动文件"
    assert list(tmp_path.glob("settings.json.bak.*")), "写盘前应留下备份"


def test_merge_dry_run_does_not_write(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    added, _ = mod.merge_allow(settings, ["mcp__vangogh"], dry_run=True, tag=TAG)
    assert added == ["mcp__vangogh"]
    assert settings.read_text(encoding="utf-8") == "{}", "dry-run 不得写盘"
    assert not list(tmp_path.glob("settings.json.bak.*"))


def test_merge_creates_missing_settings(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "nested" / "settings.json"
    mod.merge_allow(settings, ["mcp__vangogh"], tag=TAG)
    assert json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"] == ["mcp__vangogh"]


@pytest.mark.parametrize(
    "payload",
    ["{not json", '"a string"', '{"permissions": 5}', '{"permissions": {"allow": "oops"}}'],
)
def test_merge_refuses_bad_shape(tmp_path: Path, payload: str) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text(payload, encoding="utf-8")
    with pytest.raises(SystemExit):
        mod.merge_allow(settings, ["mcp__vangogh"], tag=TAG)


def test_replace_allow_swaps_stale_and_backs_up(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": ["wide", "keep"], "deny": ["x"]}}), encoding="utf-8")
    assert mod.replace_allow(settings, ["wide"], ["narrow-a", "keep"], tag=TAG) == (["wide"], ["narrow-a"])
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["permissions"] == {"allow": ["keep", "narrow-a"], "deny": ["x"]}
    assert len(list(tmp_path.glob("settings.json.bak.*"))) == 1
    # 没有旧规则：什么都不做（新增就是扩权，得走 merge_allow）
    assert mod.replace_allow(settings, ["wide"], ["narrow-b"], tag=TAG) == ([], [])
    assert len(list(tmp_path.glob("settings.json.bak.*"))) == 1


def test_backups_in_same_second_do_not_overwrite(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    for content in ("one", "two", "three"):
        settings.write_text(content, encoding="utf-8")
        mod.backup_settings(settings)
    assert sorted(p.read_text(encoding="utf-8") for p in tmp_path.glob("settings.json.bak.*")) == ["one", "three", "two"]


def test_replace_allow_can_skip_backup(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": ["wide"]}}), encoding="utf-8")
    mod.replace_allow(settings, ["wide"], ["narrow"], tag=TAG, backup=False)
    assert not list(tmp_path.glob("settings.json.bak.*"))
