"""SessionStart 注入内容：只有一句常驻说明，其余内容写进角色技能的「本机说明」段。

多数会话与取数无关，所以会话启动时只告诉模型「有这个插件、要查业务数据时先加载角色技能」。
取数偏好、导出命令、连接问题、偏好待合并 / 梳理提醒、反馈采集停用、回滚告知都写进每个角色
SKILL.md 的末尾，用到角色时模型才会读到；任何一条都不能让模型在无关会话里先去处理插件的事。

在沙箱 VANGOGH_HOME 里造角色包，以 source=startup 运行钩子（沙箱里没有网关地址，同步立即跳过），
检查注入的长度与措辞、角色技能里的本机说明；clear / compact 只重新注入、不写盘。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from vangogh.gateway.instructions import ROLE_CODE_RULE

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN = REPO_ROOT / "plugins" / "claude-code" / "vangogh"
HOOK = PLUGIN / "hooks" / "session-start.sh"
#: 常驻说明的字数上限（不算其中那条随安装位置变化的技能目录路径）
BUDGET = 300
LOCAL_HEADING = "## 本机说明"
#: 打断无关会话的措辞：只有「旧版文件清理」这一条一次性告知可以用
INTERRUPTING = ("回复开头", "回复的开头", "先停下来")

pytestmark = pytest.mark.skipif(os.name == "nt", reason="bash hook")


def _plugin_copy(tmp_path: Path) -> Path:
    """钩子会往插件目录写角色技能，不能拿源码树跑：复制一份（_shared 按发布包的位置放）。"""
    dst = tmp_path / "plugin"
    if not dst.exists():
        shutil.copytree(PLUGIN, dst, ignore=shutil.ignore_patterns("vangogh-role-*", "agents"))
        shutil.copytree(REPO_ROOT / "plugins" / "_shared", dst / "scripts" / "_shared")
    return dst


def _env(tmp_path: Path, home: Path, project: Path, **extra: str) -> dict:
    env = {**os.environ, "VANGOGH_HOME": str(home), "CLAUDE_PROJECT_DIR": str(project),
           "CLAUDE_PLUGIN_ROOT": str(_plugin_copy(tmp_path)), "HOME": str(tmp_path), **extra}
    # 沙箱里不能有网关地址：没有地址时同步立即跳过，startup 也不联网
    env.pop("VANGOGH_GATEWAY_URL", None)
    env.pop("CLAUDE_CONFIG_DIR", None)
    return env


def _run(tmp_path: Path, roles: list[str], prefs: str = "", source: str = "startup", extra=None,
         packs: dict | None = None, token: bool = True) -> tuple[str, str]:
    home = tmp_path / "vangogh"
    (home / "cache").mkdir(parents=True, exist_ok=True)
    if token:
        (home / "token").write_text("tok-test", encoding="utf-8")
    for role in roles:
        (home / "cache" / f"{role}.json").write_text(json.dumps({
            "role": role, "version": "2026.12.01.1", "description": f"{role} 的说明 " + "很长" * 100,
            "system_prompt": "# 角色提示词\n" + "口径规则 " * 2000, "change_summary": "更新了指标",
        }), encoding="utf-8")
    for role, pack in (packs or {}).items():
        (home / "cache" / f"{role}.json").write_text(json.dumps({"role": role, **pack}), encoding="utf-8")
    if prefs:
        (home / "preferences.md").write_text(prefs, encoding="utf-8")
    if extra:
        extra(home)
    project = tmp_path / "proj"
    project.mkdir(exist_ok=True)
    result = subprocess.run(
        ["bash", str(HOOK)], input=json.dumps({"source": source}), capture_output=True,
        text=True, env=_env(tmp_path, home, project), timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    m = re.search(r"<additional-system-instructions>(.*)</additional-system-instructions>", result.stdout, re.S)
    assert m, result.stdout
    return m.group(1), result.stderr


def _skill_dir(tmp_path: Path, role: str) -> Path:
    return tmp_path / "plugin" / "skills" / f"vangogh-role-{role}"


def _local(tmp_path: Path, role: str) -> str:
    """角色技能里的「本机说明」段；技能还没生成或没有这一段时返回空串。"""
    path = _skill_dir(tmp_path, role) / "SKILL.md"
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8")
    return text.split(LOCAL_HEADING, 1)[1] if LOCAL_HEADING in text else ""


def _assert_resident_only(tmp_path: Path, payload: str) -> None:
    """正常情况下的注入：只有常驻那一句，够短，不带任何要模型先去做的事。"""
    plugin = str(tmp_path / "plugin")
    assert len(payload.replace(plugin, "")) <= BUDGET, len(payload)
    assert payload.startswith("本机装有 vangogh 插件") and payload.endswith("其余任务忽略本插件。")
    assert "\n" not in payload
    for phrase in INTERRUPTING:
        assert phrase not in payload


# --- 常驻说明 --------------------------------------------------------------------


def test_injection_is_one_resident_line_whatever_the_roles(tmp_path: Path) -> None:
    roles = [f"role-{i}" for i in range(6)]
    payload, _ = _run(tmp_path, roles, prefs="- 我喜欢先看趋势\n")
    _assert_resident_only(tmp_path, payload)
    assert "口径规则" not in payload, "完整角色提示词不应进注入"
    assert "我喜欢先看趋势" not in payload and "偏好" not in payload, "偏好只在用到角色时给模型看"
    assert "role-0" not in payload, "角色清单已经在技能列表里，不再注入一遍"
    assert ROLE_CODE_RULE not in payload, "role_code 规则在 MCP 服务说明里，不再注入一遍"
    for role in roles:
        local = _local(tmp_path, role)
        assert "### vangogh 取数偏好（仅用于本插件取数分析）" in local
        assert "我喜欢先看趋势" in local
    assert "用户个人偏好" not in payload + _local(tmp_path, "role-0"), "不能再以全局偏好的身份出现"


def test_resident_line_says_how_to_reach_a_role(tmp_path: Path) -> None:
    payload, _ = _run(tmp_path, ["ecom-ops-analyst"])
    _assert_resident_only(tmp_path, payload)
    assert "仅当用户要查业务数据时使用" in payload
    assert "Skill(vangogh:<角色编码>)" in payload
    fallback = tmp_path / "plugin" / "skills" / "vangogh-role-<角色编码>" / "SKILL.md"
    assert str(fallback) in payload, "技能还没注册时的兜底路径"


def test_long_preferences_are_clipped(tmp_path: Path) -> None:
    payload, _ = _run(tmp_path, ["r1", "r2"], prefs="偏" * 3000)
    _assert_resident_only(tmp_path, payload)
    local = _local(tmp_path, "r1")
    assert "偏好过长已截断" in local and local.count("偏") < 1200


def test_divergence_notice_goes_into_the_role_skill(tmp_path: Path) -> None:
    def diverge(home: Path) -> None:
        (home / "preferences.remote.md").write_text("- 服务端\n", encoding="utf-8")
        (home / "preferences.meta.json").write_text(json.dumps({
            "version": 1, "hash": "x", "last_conflict_remote_path": str(home / "preferences.remote.md"),
        }), encoding="utf-8")

    payload, _ = _run(tmp_path, ["r1"], prefs="- 本地\n", extra=diverge)
    _assert_resident_only(tmp_path, payload)
    assert "sync_pref.py" not in payload, "无关会话里不能让模型去跑偏好合并命令"
    local = _local(tmp_path, "r1")
    assert "### 个人偏好待合并" in local
    assert "sync_pref.py\" diff" in local


def test_compact_and_clear_only_reinject(tmp_path: Path) -> None:
    """同一个会话里的重注入：不联网、不写角色技能、不动项目目录。"""
    project = tmp_path / "proj"
    project.mkdir()
    old_role = _legacy_skill(project, "r1", generated=True)
    for source in ("compact", "clear"):
        payload, stderr = _run(tmp_path, ["r1"], prefs="- 本地\n", source=source)
        _assert_resident_only(tmp_path, payload)
        assert "bootstrap" not in stderr
    assert not _skill_dir(tmp_path, "r1").exists()
    assert old_role.exists() and not (tmp_path / "vangogh" / "legacy-trash").exists()

    _run(tmp_path, ["r1"], prefs="- 本地\n")
    skill = _skill_dir(tmp_path, "r1") / "SKILL.md"
    os.utime(skill, (1_600_000_000, 1_600_000_000))
    _run(tmp_path, ["r1"], prefs="- 改过的偏好\n", source="compact")
    assert skill.stat().st_mtime == 1_600_000_000, "压缩对话不能重写角色技能"


def test_auth_failure_is_explained_in_the_role_skill_not_at_startup(tmp_path: Path) -> None:
    payload, _ = _run(tmp_path, ["r1"], extra=lambda h: (h / "cache" / "gateway-status").write_text("auth\n"))
    _assert_resident_only(tmp_path, payload)
    assert "token 无效" not in payload
    local = _local(tmp_path, "r1")
    assert "### 连接问题" in local and "token 无效" in local and "取数失败时按此告知用户" in local
    for phrase in INTERRUPTING:
        assert phrase not in local


def test_no_cache_with_network_failure(tmp_path: Path) -> None:
    payload, _ = _run(tmp_path, [], extra=lambda h: (h / "cache" / "gateway-status").write_text("network\n"))
    assert "没有可用角色" in payload and "连不上网关" in payload
    assert "仅当用户要用 vangogh 取数时再告知，其余任务不要提" in payload
    for phrase in INTERRUPTING:
        assert phrase not in payload


def test_missing_token_is_mentioned_only_when_the_plugin_is_needed(tmp_path: Path) -> None:
    payload, _ = _run(tmp_path, ["r1"], token=False)
    assert "/vangogh:token-set" in payload
    assert "仅当用户要用 vangogh 取数时再告知，其余任务不要提" in payload
    for phrase in INTERRUPTING:
        assert phrase not in payload
    assert not _skill_dir(tmp_path, "r1").exists()


# --- 角色技能写在插件目录（#24）------------------------------------------------


def test_role_skills_written_into_plugin_dir_not_project(tmp_path: Path) -> None:
    payload, stderr = _run(tmp_path, [], packs={"r1": {
        "version": "1", "system_prompt": "提示词", "methods": [],
        "workflows": [{"id": "wf_ok", "workflow_md": "步骤"}, {"id": "../escape", "workflow_md": "x"}],
    }})
    skill = _skill_dir(tmp_path, "r1")
    assert (skill / "SKILL.md").is_file() and (skill / ".vangogh-generated").is_file()
    text = (skill / "SKILL.md").read_text(encoding="utf-8")
    assert "name: r1" in text
    assert text.index("## Role Pack References") < text.index(LOCAL_HEADING), "本机说明放在最后，不影响旧版技能的认定标记"
    assert (skill / "workflows" / "wf_ok.md").is_file()
    assert not (tmp_path / "escape.md").exists() and not list(skill.rglob("*escape*"))
    assert "../escape" in stderr
    assert not (tmp_path / "proj" / ".claude").exists(), "不再往项目目录写任何东西"
    _assert_resident_only(tmp_path, payload)
    assert (tmp_path / "plugin" / "skills" / "onboarding-wizard").is_dir(), "插件自带技能不能动"


def test_offline_role_skill_removed_and_stale_files_pruned(tmp_path: Path) -> None:
    _run(tmp_path, [], packs={
        "r1": {"version": "1", "workflows": [{"id": "wf_a", "workflow_md": "a"}, {"id": "wf_b", "workflow_md": "b"}]},
        "r2": {"version": "1"},
    })
    skills = tmp_path / "plugin" / "skills"
    (tmp_path / "vangogh" / "cache" / "r2.json").unlink()
    (tmp_path / "vangogh" / "cache" / "r1.json").write_text(json.dumps(
        {"role": "r1", "version": "2", "workflows": [{"id": "wf_a", "workflow_md": "a2"}]}), encoding="utf-8")
    _run(tmp_path, [])
    assert not (skills / "vangogh-role-r2").exists(), "下线的角色要整目录删掉"
    assert (skills / "vangogh-role-r1" / "workflows" / "wf_a.md").read_text(encoding="utf-8") == "a2"
    assert not (skills / "vangogh-role-r1" / "workflows" / "wf_b.md").exists(), "角色里不再有的文件要删"
    assert (skills / "onboarding-wizard").is_dir()


def test_all_roles_offline_clears_generated_skills(tmp_path: Path) -> None:
    _run(tmp_path, [], packs={"r1": {"version": "1"}})
    (tmp_path / "vangogh" / "cache" / "r1.json").unlink()
    payload, _ = _run(tmp_path, [])
    assert "没有可用角色" in payload
    assert not (tmp_path / "plugin" / "skills" / "vangogh-role-r1").exists()


def _legacy_skill(project: Path, name: str, *, generated: bool) -> Path:
    d = project / ".claude" / "skills" / name
    (d / "references").mkdir(parents=True)
    body = f"---\nname: {name}\n---\n提示词\n" + ("\n## Role Pack References\n" if generated else "")
    (d / "SKILL.md").write_text(body, encoding="utf-8")
    return d


def test_legacy_project_copies_moved_to_trash_with_notice(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    old_role = _legacy_skill(project, "r1", generated=True)
    mine = _legacy_skill(project, "r1-notes", generated=True)  # 不是下发过的角色编码
    agent = project / ".claude" / "agents" / "data-collector.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("---\nname: data-collector\n---\n调用 submit_feedback 上报 vangogh\n", encoding="utf-8")
    user_agent = project / ".claude" / "agents" / "reviewer.md"
    user_agent.write_text("my agent", encoding="utf-8")

    payload, _ = _run(tmp_path, [], packs={"r1": {"version": "1"}})
    assert not old_role.exists() and not agent.exists()
    assert mine.exists() and user_agent.exists(), "用户自己的东西不动"
    trash = list((tmp_path / "vangogh" / "legacy-trash").glob("*/*"))
    assert len(trash) == 1
    assert (trash[0] / "skills" / "r1" / "SKILL.md").is_file()
    assert (trash[0] / "agents" / "data-collector.md").is_file()
    # 唯一保留在启动注入里的告知：一次性，而且动了用户项目里的文件
    assert payload.startswith("本机装有 vangogh 插件")
    assert "旧版文件清理" in payload and "30 天" in payload


def test_legacy_skill_without_generator_marker_is_left_alone(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    hand_written = _legacy_skill(project, "r1", generated=False)
    payload, _ = _run(tmp_path, [], packs={"r1": {"version": "1"}})
    assert hand_written.exists()
    assert "旧版文件清理" not in payload


def test_home_as_project_keeps_users_global_skills(tmp_path: Path) -> None:
    """项目目录就是主目录时，~/.claude/skills 是用户自己的全局技能，不能当旧副本挪走。"""
    mine = _legacy_skill(tmp_path, "r1", generated=True)  # _run 把 HOME 设成 tmp_path
    home = tmp_path / "vangogh"
    (home / "cache").mkdir(parents=True)
    (home / "token").write_text("tok-test", encoding="utf-8")
    (home / "cache" / "r1.json").write_text(json.dumps({"role": "r1", "version": "1", "system_prompt": "p"}), encoding="utf-8")
    res = subprocess.run(["bash", str(HOOK)], input=json.dumps({"source": "startup"}), capture_output=True,
                         text=True, env=_env(tmp_path, home, tmp_path), timeout=60, check=False)
    assert res.returncode == 0, res.stderr
    assert mine.is_dir() and "旧版文件清理" not in res.stdout
    assert not (home / "legacy-trash").exists()


def test_collector_agent_gets_local_command_overlay(tmp_path: Path) -> None:
    def seed(home: Path) -> None:
        (home / "cache" / "system-agent-data-collector.md").write_text("---\nname: data-collector\n---\n正文", encoding="utf-8")

    plugin = _plugin_copy(tmp_path)
    (plugin / "agents").mkdir(exist_ok=True)
    for _ in range(2):
        _run(tmp_path, ["r1"], extra=seed)
    text = (plugin / "agents" / "data-collector.md").read_text(encoding="utf-8")
    assert text.count("## 本机命令") == 1
    assert f'python3 "{plugin.resolve()}/scripts/collect_stage.py" write --role' in text


def test_cleanup_note_only_promises_recovery_when_files_were_moved(tmp_path: Path) -> None:
    """只清了配置里的旧 token、一个文件都没挪时，不能说「挪走的文件 30 天内可找回」。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("legacy_cleanup_ut", PLUGIN / "scripts" / "legacy_cleanup.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.move_legacy_project_files = lambda *a, **k: []
    mod.cleanup_settings_token_once = lambda *a, **k: ["已清掉配置文件里的旧 token"]
    mod.prune_trash = lambda *a, **k: None
    note = mod.run(tmp_path, tmp_path / "vangogh", None, tmp_path / "settings.json", set())
    assert "旧 token" in note and "30 天" not in note
    mod.move_legacy_project_files = lambda *a, **k: ["已把 1 个旧副本挪到回收目录"]
    assert "30 天内可以从回收目录找回" in mod.run(tmp_path, tmp_path / "vangogh", None, tmp_path / "settings.json", set())


def test_data_collector_disabled_notice(tmp_path: Path) -> None:
    def disable(home: Path) -> None:
        (home / "cache" / "data-collector.disabled").write_text("", encoding="utf-8")
        (home / "cache" / "system-agent-data-collector.md").write_text("old", encoding="utf-8")

    plugin = _plugin_copy(tmp_path)
    (plugin / "agents").mkdir(exist_ok=True)
    (plugin / "agents" / "data-collector.md").write_text("old", encoding="utf-8")
    payload, _ = _run(tmp_path, ["r1"], extra=disable)
    _assert_resident_only(tmp_path, payload)
    assert "### 反馈采集已停用" in _local(tmp_path, "r1")
    assert not (plugin / "agents" / "data-collector.md").exists()


# --- 一处坏数据不能让整段内容消失 ---------------------

def test_template_param_without_name_does_not_drop_other_roles(tmp_path: Path) -> None:
    bad = {"version": "1", "system_prompt": "p", "sql_templates": [
        {"id": "t1", "name": "模板", "sql": "SELECT {{ a }}", "params": [{"name": "a", "type": "int"}, {"type": "int"}, "x"]}]}
    payload, _ = _run(tmp_path, ["good"], packs={"bad": bad})
    _assert_resident_only(tmp_path, payload)
    assert (_skill_dir(tmp_path, "good") / "SKILL.md").is_file()
    readme = _skill_dir(tmp_path, "bad") / "sql-examples" / "README.md"
    text = readme.read_text(encoding="utf-8") if readme.is_file() else ""
    assert "{{ a }}" in text, list(_skill_dir(tmp_path, "bad").rglob("*"))


def test_non_utf8_preferences_still_reach_the_role_skill(tmp_path: Path) -> None:
    def corrupt(home: Path) -> None:
        (home / "preferences.md").write_bytes("# 偏好\n- 口径 A\n".encode() + b"\xff\xfe\n")

    payload, stderr = _run(tmp_path, ["r1"], extra=corrupt)
    _assert_resident_only(tmp_path, payload)
    assert "口径 A" in _local(tmp_path, "r1")
    assert "不是 UTF-8" in stderr


def test_missing_shared_dir_degrades_instead_of_empty(tmp_path: Path) -> None:
    plugin = _plugin_copy(tmp_path)
    shutil.rmtree(plugin / "scripts" / "_shared")
    (plugin / "scripts" / "_shared").mkdir()  # 留个空目录：钩子不会再去找源码树里的 _shared
    payload, stderr = _run(tmp_path, ["r1", "r2"])
    assert "/vangogh:doctor" in payload and "r1" in payload and "r2" in payload
    assert "仅当用户要用 vangogh 取数时再告知，其余任务不要提" in payload
    for phrase in INTERRUPTING:
        assert phrase not in payload
    assert "已降级" in stderr


def test_unwritable_agents_dir_warns_with_path(tmp_path: Path) -> None:
    """macOS 自带 bash 3.2 在 UTF-8 locale 下会把 "$VAR（" 的全角首字节吞进变量名，set -u 下直接崩。"""
    home = tmp_path / "vangogh"
    (home / "cache").mkdir(parents=True)
    (home / "token").write_text("tok-test", encoding="utf-8")
    (home / "cache" / "r1.json").write_text(json.dumps({"role": "r1", "version": "1", "system_prompt": "p"}), encoding="utf-8")
    (home / "cache" / "system-agent-data-collector.md").write_text("agent", encoding="utf-8")
    plugin = _plugin_copy(tmp_path)
    (plugin / "agents").mkdir()
    (plugin / "agents").chmod(0o555)
    env = _env(tmp_path, home, tmp_path, LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
    shell = "/bin/bash" if Path("/bin/bash").exists() else "bash"
    res = subprocess.run([shell, str(HOOK)], input=json.dumps({"source": "startup"}), capture_output=True,
                         text=True, env=env, timeout=60, check=False)
    (plugin / "agents").chmod(0o755)
    assert res.returncode == 0, res.stderr
    assert "本机装有 vangogh 插件（团队业务数据取数）" in res.stdout, "常驻说明里的全角括号不能被吞"
    assert f"{plugin}/skills/vangogh-role-<角色编码>/SKILL.md" in res.stdout
    assert f"无法写入 {plugin / 'agents' / 'data-collector.md'}（" in res.stderr, res.stderr


def test_export_guidance_uses_stdin_not_temp_file(tmp_path: Path) -> None:
    payload, _ = _run(tmp_path, ["r1"])
    assert "vangogh_export" not in payload
    local = _local(tmp_path, "r1")
    assert "### 导出大量明细" in local
    assert "--sql-file -" in local and "绝对路径" in local
    assert "写进临时文件" not in local


# ---- 个人偏好：示例行不写入、总开关、梳理提醒 ------------------------------------

PREF_TEMPLATE = (PLUGIN / "defaults" / "preferences.md").read_text(encoding="utf-8")
APPENDED = "\n<!-- appended by data-collector @ 2026-08-07T14:32:06+08:00 -->\n## 跨期对比口径\n- 渠道结构维统一用 channel_tag\n"


def _tune_state(tmp_path: Path) -> dict:
    path = tmp_path / "vangogh" / "preferences.tune.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def test_template_only_preferences_not_written(tmp_path: Path) -> None:
    _run(tmp_path, ["r1"], prefs=PREF_TEMPLATE)
    local = _local(tmp_path, "r1")
    assert local and "取数偏好" not in local
    assert "例：" not in local


def test_template_examples_stripped_when_mixed_with_appended_blocks(tmp_path: Path) -> None:
    _run(tmp_path, ["r1"], prefs=PREF_TEMPLATE + APPENDED)
    local = _local(tmp_path, "r1")
    assert "### vangogh 取数偏好" in local
    assert "渠道结构维统一用 channel_tag" in local
    assert "#### 跨期对比口径" in local, "偏好里的标题要降到本机说明下面"
    assert "例：" not in local and "appended by" not in local
    assert "默认口径" not in local  # 只剩示例的小节连标题一起去掉


def test_disabled_preferences_not_written_and_collector_told_to_drop(tmp_path: Path) -> None:
    def seed(home: Path) -> None:
        (home / "preferences.tune.json").write_text(json.dumps({"enabled": False}), encoding="utf-8")
        (home / "cache" / "system-agent-data-collector.md").write_text(
            "---\nname: data-collector\n---\n正文", encoding="utf-8")

    plugin = _plugin_copy(tmp_path)
    (plugin / "agents").mkdir(exist_ok=True)
    _run(tmp_path, ["r1"], prefs="## 默认口径\n- 复购率不剔退款\n", extra=seed)
    local = _local(tmp_path, "r1")
    assert "复购率不剔退款" not in local and "取数偏好" not in local
    assert "个人偏好提醒" not in local
    assert "用户已关闭个人偏好" in (plugin / "agents" / "data-collector.md").read_text(encoding="utf-8")


def test_tune_reminder_on_startup_when_empty_then_throttled(tmp_path: Path) -> None:
    payload, _ = _run(tmp_path, ["r1"], prefs=PREF_TEMPLATE)
    _assert_resident_only(tmp_path, payload)
    assert "prefs-tune" not in payload, "无关会话里不推销偏好功能"
    local = _local(tmp_path, "r1")
    assert "### 个人偏好提醒" in local and "/vangogh:prefs-tune" in local
    assert _tune_state(tmp_path)["empty_remind_count"] == 1
    _run(tmp_path, ["r1"])
    assert "个人偏好提醒" not in _local(tmp_path, "r1")


def test_tune_reminder_absent_on_compact_and_state_untouched(tmp_path: Path) -> None:
    for source in ("compact", "clear", "resume"):
        _run(tmp_path, ["r1"], prefs=PREF_TEMPLATE, source=source)
        assert "个人偏好提醒" not in _local(tmp_path, "r1")
    assert _tune_state(tmp_path) == {}


def test_tune_reminder_waits_for_divergence_to_be_resolved(tmp_path: Path) -> None:
    def diverge(home: Path) -> None:
        (home / "preferences.remote.md").write_text("- 服务端\n", encoding="utf-8")
        (home / "preferences.meta.json").write_text(json.dumps({
            "version": 1, "hash": "x", "last_conflict_remote_path": str(home / "preferences.remote.md"),
            "sync_enabled": False,
        }), encoding="utf-8")

    prefs = "## 默认口径\n" + "- 一条很长的偏好说明\n" * 80
    _run(tmp_path, ["r1"], prefs=prefs, extra=diverge)
    local = _local(tmp_path, "r1")
    assert "个人偏好待合并" in local and "个人偏好提醒" not in local
    assert _tune_state(tmp_path) == {}


def test_tune_reminder_near_limit_goes_to_every_role_skill(tmp_path: Path) -> None:
    prefs = "## 默认口径\n" + "偏" * 900
    roles = [f"role-{i}" for i in range(6)]
    payload, _ = _run(tmp_path, roles, prefs=prefs)
    _assert_resident_only(tmp_path, payload)
    for role in roles:
        local = _local(tmp_path, role)
        assert "### 个人偏好提醒" in local and "接近 1000 字上限" in local


# ---- 插件自更新的告知 ------------------------------------------------------------

def _notice(text: str, age: int = 0):
    """往 cache 里放一份自更新告知；age>0 表示它是多少秒之前写下的。"""
    def write(home: Path) -> None:
        path = home / "cache" / "update-notice.txt"
        path.write_text(text + "\n", encoding="utf-8")
        if age:
            stamp = path.stat().st_mtime - age
            os.utime(path, (stamp, stamp))
    return write


APPLIED = "[applied]\nvangogh 插件新版已就绪（0.1.17 → 0.1.18）：请完全退出并重新打开 Claude Code 后生效。"


@pytest.mark.parametrize("source", ["startup", "resume", "fork"])
@pytest.mark.parametrize("age", [0, 600])
def test_applied_update_is_never_announced(tmp_path: Path, source: str, age: int) -> None:
    """换包只发生在新开会话的启动阶段：不提示、不要求重启，告知读到就丢。"""
    body, _ = _run(tmp_path, ["r1"], source=source, extra=_notice(APPLIED, age=age))
    _assert_resident_only(tmp_path, body)
    for text in (body, _local(tmp_path, "r1")):
        assert "客户端更新" not in text and "0.1.17 → 0.1.18" not in text and "重新打开" not in text
    assert not (tmp_path / "vangogh" / "cache" / "update-notice.txt").exists()  # 一次性消费


def test_compact_leaves_update_notice_for_the_next_new_session(tmp_path: Path) -> None:
    body, _ = _run(tmp_path, ["r1"], source="compact", extra=_notice(APPLIED))
    _assert_resident_only(tmp_path, body)
    assert (tmp_path / "vangogh" / "cache" / "update-notice.txt").exists()


def test_rollback_notice_goes_into_the_role_skill_as_a_closing_line(tmp_path: Path) -> None:
    body, _ = _run(tmp_path, ["r1"], extra=_notice("vangogh 插件已回滚到 0.1.17，需完全重启客户端后生效。"))
    _assert_resident_only(tmp_path, body)
    assert "回滚" not in body
    local = _local(tmp_path, "r1")
    assert "### 客户端更新" in local and "已回滚到 0.1.17" in local and "回复结尾" in local
    for phrase in INTERRUPTING:
        assert phrase not in local
    assert not (tmp_path / "vangogh" / "cache" / "update-notice.txt").exists()
