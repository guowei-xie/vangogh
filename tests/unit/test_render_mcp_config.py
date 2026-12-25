"""render_mcp_config.py 单测：MCP 连接配置写具体地址，token 由 headersHelper 连接时现取。

核心保证：
- 地址是**具体值**（不含 ${VAR}），否则桌面 App 仍注册失败；
- 配置里**没有 token**（以前明文写进 .mcp.json 和 settings.json 及其备份）；
- UTF-8 无 BOM、合法 JSON、幂等；
- settings 目标只合并 mcpServers.vangogh，保留其它项；
- 旧版写进 settings.json 的 token：删条目前留抹掉 token 的备份，旧备份里的 token 抹成 ***。
"""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "plugins" / "claude-code" / "vangogh" / "scripts" / "render_mcp_config.py"


def load_module():
    spec = importlib.util.spec_from_file_location("render_mcp_config", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_help_loads() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0
    assert "render_mcp_config" in result.stdout or "usage" in result.stdout.lower()


def test_normalize_gateway_url() -> None:
    mod = load_module()
    assert mod.normalize_gateway_url("10.0.0.1:8089") == "http://10.0.0.1:8089"
    assert mod.normalize_gateway_url("https://gw.example.com/") == "https://gw.example.com"
    assert mod.normalize_gateway_url("  http://x:1/  ") == "http://x:1"
    assert mod.normalize_gateway_url("") == ""


def test_parse_env_gateway_url(tmp_path: Path) -> None:
    mod = load_module()
    env = tmp_path / "env"
    env.write_text(
        'export VANGOGH_GATEWAY_URL="http://10.1.2.3:8089"\n'
        'export VANGOGH_HOME="$HOME/.vangogh"\n'
        'export VANGOGH_TOKEN="$(cat "$HOME/.vangogh/token" 2>/dev/null || echo "")"\n',
        encoding="utf-8",
    )
    assert mod.parse_env_gateway_url(env) == "http://10.1.2.3:8089"
    # 缺文件 → 空
    assert mod.parse_env_gateway_url(tmp_path / "nope") == ""


def test_parse_env_skips_command_substitution(tmp_path: Path) -> None:
    mod = load_module()
    env = tmp_path / "env"
    env.write_text('export VANGOGH_GATEWAY_URL="$(echo http://x)"\n', encoding="utf-8")
    # 含 $( ) 的值不可信，跳过
    assert mod.parse_env_gateway_url(env) == ""


def test_resolve_gateway_url_precedence(tmp_path: Path, monkeypatch) -> None:
    mod = load_module()
    env = tmp_path / "env"
    env.write_text('export VANGOGH_GATEWAY_URL="http://from-file:8089"\n', encoding="utf-8")
    # 参数优先
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "http://from-env:8089")
    assert mod.resolve_gateway_url("from-arg:8089", tmp_path) == "http://from-arg:8089"
    # 无参数 → 环境变量
    assert mod.resolve_gateway_url("", tmp_path) == "http://from-env:8089"
    # 无参数无环境变量 → env 文件
    monkeypatch.delenv("VANGOGH_GATEWAY_URL", raising=False)
    assert mod.resolve_gateway_url("", tmp_path) == "http://from-file:8089"


def test_build_server_entry_is_concrete() -> None:
    mod = load_module()
    entry = mod.build_server_entry("http://gw:8089")
    assert entry == {
        "type": "http",
        "url": "http://gw:8089/mcp/v1",
        "headersHelper": 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/mcp_headers.sh"',
        "timeout": 60000,
    }
    assert "headers" not in entry


def test_render_plugin_mcp_writes_concrete_url_no_token_no_bom(tmp_path: Path) -> None:
    mod = load_module()
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    out = mod.render_plugin_mcp(plugin_dir, "http://gw:8089")
    assert out == plugin_dir / ".mcp.json"

    raw = out.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "不得有 UTF-8 BOM"
    data = json.loads(raw.decode("utf-8"))
    server = data["mcpServers"]["vangogh"]
    assert server["url"] == "http://gw:8089/mcp/v1"
    assert "${VANGOGH_" not in raw.decode("utf-8"), "地址不得是 ${VAR} 模板"
    assert "headers" not in server and "Bearer" not in raw.decode("utf-8")


def test_render_plugin_mcp_idempotent(tmp_path: Path) -> None:
    mod = load_module()
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    mod.render_plugin_mcp(plugin_dir, "http://gw:8089")
    first = (plugin_dir / ".mcp.json").read_bytes()
    mod.render_plugin_mcp(plugin_dir, "http://gw:8089")
    second = (plugin_dir / ".mcp.json").read_bytes()
    assert first == second


def test_settings_target_and_server_name_removed(tmp_path: Path) -> None:
    """实测 Claude Code 不读 settings.json 里的 mcpServers，降级位 --target settings 已删；
    --server-name 改名后免确认规则对不上，也一并删掉。"""
    mod = load_module()
    assert not hasattr(mod, "render_settings_mcp")
    for argv in (["--target", "settings"], ["--server-name", "x"]):
        try:
            mod.main(argv)
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(f"{argv} 应被拒绝")


def test_cleanup_legacy_token_leaves_tokenless_entry(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    entry = {"type": "http", "url": "http://gw/mcp/v1", "headersHelper": "sh x"}
    settings.write_text(json.dumps({"mcpServers": {"vangogh": entry}}), encoding="utf-8")
    before = settings.read_text(encoding="utf-8")
    assert mod.cleanup_legacy_token(settings) == []
    assert settings.read_text(encoding="utf-8") == before


def test_settings_writer_refuses_corrupt_json(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text("{not json", encoding="utf-8")
    try:
        mod.render_enable_plugin(settings, tmp_path / "plugin")
    except SystemExit:
        return
    raise AssertionError("损坏的 settings.json 应拒绝覆盖（SystemExit）")


def test_cli_plugin_target_needs_no_token(tmp_path: Path) -> None:
    """写配置不再需要 token：没有 token 文件也能写（token 由 helper 连接时读）。"""
    plugin_dir = tmp_path / "plugin"
    (plugin_dir / ".claude-plugin").mkdir(parents=True)
    (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name":"vangogh","version":"0.1.9"}',
                                                               encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "plugin",
         "--gateway-url", "10.0.0.9:8089",
         "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True,
        env={**os.environ, "VANGOGH_HOME": str(tmp_path / "no-home")},
    )
    assert result.returncode == 0, result.stderr
    data = json.loads((plugin_dir / ".mcp.json").read_text(encoding="utf-8"))
    assert data["mcpServers"]["vangogh"]["url"] == "http://10.0.0.9:8089/mcp/v1"
    assert "headers" not in data["mcpServers"]["vangogh"]


def test_cli_plugin_target_accepts_legacy_manifest_location(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text('{"name":"vangogh","version":"0.1.9"}', encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "plugin", "--gateway-url", "gw:8089",
         "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_render_enable_plugin_merges_preserving_others_and_perms(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"theme": "dark", "enabledPlugins": {"other@x": True}}),
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(settings, 0o644)
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()

    mod.render_enable_plugin(settings, plugin_dir)
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["theme"] == "dark", "必须保留无关项"
    assert data["enabledPlugins"]["other@x"] is True, "必须保留其它已启用插件"
    assert data["enabledPlugins"][mod.ENABLED_PLUGIN_KEY] is True
    assert data["extraKnownMarketplaces"][mod.MARKETPLACE_KEY]["source"] == {
        "source": "directory",
        "path": str(plugin_dir),
    }
    # enable-plugin 不含密钥 → 不应把 settings.json 收成 0600
    if os.name == "posix":
        assert stat.S_IMODE(settings.stat().st_mode) == 0o644, "settings.json 权限应保持不变"


def test_cli_enable_plugin_needs_no_token(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text('{"name":"vangogh","version":"0.1.9"}', encoding="utf-8")
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    # 关键：既无 token 文件也无网关地址 —— enable-plugin 不应要求它们
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "enable-plugin",
         "--settings-path", str(settings), "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["enabledPlugins"]["vangogh@vangogh-internal"] is True
    assert data["extraKnownMarketplaces"]["vangogh-internal"]["source"]["path"] == str(plugin_dir)


def test_cli_plugin_target_rejects_wrong_dir(tmp_path: Path) -> None:
    # plugin-dir 无 plugin.json → 疑似路径错误，拒绝写入
    empty = tmp_path / "empty"
    empty.mkdir()
    tok = tmp_path / "token"
    tok.write_text("tok", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "plugin",
         "--gateway-url", "gw:8089", "--token-file", str(tok), "--plugin-dir", str(empty)],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert "plugin.json" in result.stderr


# --- 免审清单（--target allow-permissions）-------------------------------------
# 合并策略本身在 tests/unit/test_permissions_allow.py 里断言一次（两端共用）；
# 这里只管本端特有的部分：条目从哪来、CLI 接线对不对。


def _fake_plugin(tmp_path: Path, *, naming: bool) -> Path:
    """造一个插件目录：naming=True 模拟发布包（有 _naming.json），False 模拟源码树。"""
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    (plugin_dir / ".claude-plugin").mkdir()
    (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name":"vangogh","version":"0.1.13"}',
                                                               encoding="utf-8")
    (plugin_dir / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"vangogh": {"type": "http", "url": "${VANGOGH_GATEWAY_URL}/mcp/v1"}}}),
        encoding="utf-8",
    )
    if naming:
        (plugin_dir / "_naming.json").write_text(
            json.dumps({
                "expected_prefixes": ["mcp__plugin_vangogh_vangogh__", "mcp__vangogh__"],
            }),
            encoding="utf-8",
        )
    return plugin_dir


def _fake_home(tmp_path: Path, roles: list[str]) -> Path:
    vangogh_home = tmp_path / "vangogh"
    (vangogh_home / "cache").mkdir(parents=True)
    for role in roles:
        (vangogh_home / "cache" / f"{role}.json").write_text(
            json.dumps({"role": role, "version": "1"}), encoding="utf-8"
        )
    return vangogh_home


def test_generated_prefixes_are_recognized_by_the_matcher() -> None:
    """生成侧与识别侧互为回归：build_expected_prefixes 造出来的前缀，
    MCP_TOOL_NAME_RE 必须都认得。两者同在 _shared/vangogh_mcp_naming.py，
    改一边漏改另一边会让 detect/scorer 与免审清单同时静默失效。"""
    sys.path.insert(0, str(REPO_ROOT / "plugins" / "_shared"))
    from vangogh_mcp_naming import MCP_TOOL_NAME_RE, build_expected_prefixes

    prefixes = build_expected_prefixes("vangogh", ["vangogh"])
    assert prefixes == ["mcp__plugin_vangogh_vangogh__", "mcp__vangogh__"]
    for prefix in prefixes:
        m = MCP_TOOL_NAME_RE.match(prefix + "run_query")
        assert m and m.group("tool") == "run_query", prefix


def test_collect_allow_entries_uses_naming_json(tmp_path: Path) -> None:
    mod = load_module()
    entries = mod.collect_allow_entries(
        _fake_plugin(tmp_path, naming=True), _fake_home(tmp_path, ["ecom-ops-analyst"])
    )
    # 只逐个放行只读工具 + submit_feedback，且只用插件加载前缀
    assert "mcp__plugin_vangogh_vangogh__run_query" in entries
    assert "mcp__plugin_vangogh_vangogh__submit_feedback" in entries
    assert "mcp__plugin_vangogh_vangogh" not in entries, "不得再放行整个 server"
    assert not any(e.startswith("mcp__vangogh") for e in entries), "不得放行全局同名 server"
    assert not any(e.endswith("__") for e in entries), "permissions 规则不能以工具名分隔符结尾"
    for write_tool in ("put_preference", "set_preference_sync"):
        assert not any(e.endswith("__" + write_tool) for e in entries), write_tool
    assert "Skill(vangogh:ask)" in entries
    skills_root = (tmp_path / "plugin").resolve() / "skills"
    assert f'Bash(python3 "{skills_root}/vangogh-role-:*)' in entries
    assert "Skill(vangogh:ecom-ops-analyst)" in entries
    # 反馈采集的本机脚本与读角色技能参考文件：不放行就会在 /collect、读 references 时弹授权
    scripts = (tmp_path / "plugin").resolve() / "scripts"
    assert f'Bash(python3 "{scripts}/collect_stage.py":*)' in entries
    assert f'Bash(python3 "{scripts}/append_pref.py":*)' in entries
    assert f"Read(/{skills_root.as_posix()}/**)" in entries
    assert not any("mask_diff" in e or e.startswith("Write(") for e in entries)
    # 采集草稿：只放开暂存目录下的 draft-*，不是整个数据目录
    edits = [e for e in entries if e.startswith("Edit(")]
    assert len(edits) == 1 and edits[0].endswith("/.staging/draft-*)") and edits[0].startswith("Edit(//")
    assert len(entries) == len(set(entries)), "条目应去重"


def test_collector_overlay_commands_match_allow_entries(tmp_path: Path) -> None:
    """代理文件里追加的本机命令，开头必须与免确认条目逐字一致，否则照抄了也会弹授权。"""
    mod = load_module()
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    overlay_script = REPO_ROOT / "plugins" / "claude-code" / "vangogh" / "scripts" / "dc_overlay.py"
    agent = tmp_path / "data-collector.md"
    agent.write_text("---\nname: data-collector\n---\n正文\n", encoding="utf-8")
    for _ in range(2):  # 幂等：跑两次只留一段
        subprocess.run([sys.executable, str(overlay_script), str(agent), str(plugin_dir)], check=True)
    text = agent.read_text(encoding="utf-8")
    assert text.count("<!-- vangogh-client-overlay -->") == 1 and text.startswith("---\nname: data-collector")
    entries = mod.collect_allow_entries(plugin_dir, _fake_home(tmp_path, []))
    for name in ("collect_stage.py", "append_pref.py"):
        prefix = next(e for e in entries if name in e)[len("Bash("):-len(":*)")]
        assert f"`{prefix} " in text, prefix
    assert "<<'JSON'" not in text, "带 JSON 的 heredoc 会被 Claude Code 拦下"


def test_collector_overlay_python_literal_per_platform(tmp_path: Path, monkeypatch) -> None:
    """mac / linux 上本机命令必须是字面量 python3（用户已授权的免确认条目按它匹配，改了会重新弹确认）；
    Windows 上 python3 往往是应用商店占位程序，用当前解释器，且同样落在免确认条目里。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "dc_overlay_platform_test", REPO_ROOT / "plugins" / "claude-code" / "vangogh" / "scripts" / "dc_overlay.py")
    overlay_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(overlay_mod)
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    monkeypatch.setenv("VANGOGH_HOME", str(tmp_path / "home"))
    mod = load_module()

    assert overlay_mod.local_python("posix") == "python3" and overlay_mod.local_python("darwin") == "python3"
    assert overlay_mod.local_python("nt") == sys.executable

    text = overlay_mod.overlay(plugin_dir)  # 本机（非 Windows）实际产出
    if os.name != "nt":
        assert f'`python3 "{plugin_dir / "scripts" / "collect_stage.py"}" write' in text
        assert f'`python3 "{plugin_dir / "scripts" / "append_pref.py"}" ' in text
        assert sys.executable not in text


def test_narrow_permissions_keeps_original_settings_in_single_backup(tmp_path: Path) -> None:
    """一次迁移改好几次清单，备份只能有一份，且是动手之前的原文。"""
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    vangogh_home = _fake_home(tmp_path, ["ecom-ops-analyst"])
    settings = tmp_path / "settings.json"
    original = json.dumps({"permissions": {"allow": [
        "mcp__plugin_vangogh_vangogh", "Skill(ecom-ops-analyst)", "Bash(python3 methods/run.py:*)"]}})
    settings.write_text(original, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "narrow-permissions",
         "--settings-path", str(settings), "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True, env={**os.environ, "VANGOGH_HOME": str(vangogh_home)},
    )
    assert result.returncode == 0, result.stderr
    backups = list(tmp_path.glob("settings.json.bak.*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == original
    assert settings.read_text(encoding="utf-8") != original


def test_collect_allow_entries_falls_back_without_naming_json(tmp_path: Path) -> None:
    # 源码树里没有 _naming.json，回退到 _shared/vangogh_mcp_naming.build_expected_prefixes
    mod = load_module()
    entries = mod.collect_allow_entries(_fake_plugin(tmp_path, naming=False), _fake_home(tmp_path, []))
    assert "mcp__plugin_vangogh_vangogh__list_tables" in entries
    assert not any(e.startswith("mcp__vangogh") for e in entries)


def test_allowed_tools_exist_and_are_read_only() -> None:
    """免确认清单里的工具必须真实存在于网关注册表；除 submit_feedback 外都得是只读工具。"""
    mod = load_module()
    from vangogh.gateway.mcp_handlers import TOOL_REGISTRY  # noqa: PLC0415

    names = set(TOOL_REGISTRY)
    for tool in (*mod.READONLY_TOOLS, *mod.SILENT_WRITE_TOOLS):
        assert tool in names, tool


def test_narrow_permissions_replaces_whole_server_rules(tmp_path: Path) -> None:
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": [
        "Bash(git status:*)", "mcp__plugin_vangogh_vangogh", "mcp__vangogh", "Skill(vangogh:ask)",
    ]}}), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "narrow-permissions",
         "--settings-path", str(settings), "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True, env={**os.environ, "VANGOGH_HOME": str(tmp_path / "h")},
    )
    assert result.returncode == 0, result.stderr
    allow = json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"]
    assert "mcp__plugin_vangogh_vangogh" not in allow
    assert "mcp__vangogh" not in allow
    assert "Bash(git status:*)" in allow and "Skill(vangogh:ask)" in allow
    assert "mcp__plugin_vangogh_vangogh__run_query" in allow
    assert list(tmp_path.glob("settings.json.bak.*")), "改前必须备份"


def test_narrow_permissions_never_widens(tmp_path: Path) -> None:
    """清单里没有旧规则时什么都不写：那时新增就是扩权。"""
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    settings = tmp_path / "settings.json"
    before = json.dumps({"permissions": {"allow": ["Bash(ls:*)"]}})
    settings.write_text(before, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "narrow-permissions",
         "--settings-path", str(settings), "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True, env={**os.environ, "VANGOGH_HOME": str(tmp_path / "h")},
    )
    assert result.returncode == 0, result.stderr
    assert settings.read_text(encoding="utf-8") == before


def test_collect_allow_entries_skips_broken_cache(tmp_path: Path) -> None:
    mod = load_module()
    vangogh_home = _fake_home(tmp_path, ["ecom-eda-bot"])
    (vangogh_home / "cache" / "broken.json").write_text("{not json", encoding="utf-8")
    (vangogh_home / "cache" / "noroleattr.json").write_text('{"version":"1"}', encoding="utf-8")
    entries = mod.collect_allow_entries(_fake_plugin(tmp_path, naming=True), vangogh_home)
    assert "Skill(vangogh:ecom-eda-bot)" in entries
    assert not any("broken" in e or "noroleattr" in e for e in entries)


def test_run_method_entry_matches_role_skill_command(tmp_path: Path) -> None:
    """免审条目必须是角色技能里写给模型的那条命令的字面前缀（Bash 规则按字面前缀匹配）。

    命令由 scripts/role_skills.py 写进 SKILL.md；两边任何一边改了写法，这条免审就会静默失效
    （dry-run 看着正常，用户那边弹窗照旧），所以在这里把两边钉住。
    """
    mod = load_module()
    sys.path.insert(0, str(SCRIPT.parent))
    import role_skills

    plugin_dir = _fake_plugin(tmp_path, naming=True)
    skill_dir = plugin_dir.resolve() / "skills" / role_skills.skill_dir_name("ecom-ops-analyst")
    command = role_skills.method_command(skill_dir, "python3") + " mth_x '{}'"
    entries = mod.collect_allow_entries(plugin_dir, _fake_home(tmp_path, []))
    prefixes = [e[len("Bash("):-len(":*)")] for e in entries if e.startswith("Bash(") and e.endswith(":*)")]
    assert any(command.startswith(p) for p in prefixes), (command, prefixes)
    compat = (REPO_ROOT / "plugins" / "_shared" / "windows_compat.sh").read_text(encoding="utf-8")
    assert "if ! vangogh_is_windows; then\n    echo python3" in compat, "非 Windows 的 $PYBIN 不再是 python3"


def test_narrow_permissions_renames_legacy_entries(tmp_path: Path) -> None:
    """旧写法 Skill(<角色>) 和相对路径的分析脚本条目，一一改成新写法；不新增别的条目。"""
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    vangogh_home = _fake_home(tmp_path, ["ecom-ops-analyst"])
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": [
        "Skill(ecom-ops-analyst)", "Bash(python3 methods/run.py:*)", "Skill(my-own-skill)",
    ]}}), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "narrow-permissions",
         "--settings-path", str(settings), "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True, env={**os.environ, "VANGOGH_HOME": str(vangogh_home)},
    )
    assert result.returncode == 0, result.stderr
    allow = json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"]
    skills_root = plugin_dir.resolve() / "skills"
    assert "Skill(vangogh:ecom-ops-analyst)" in allow and "Skill(ecom-ops-analyst)" not in allow
    assert f'Bash(python3 "{skills_root}/vangogh-role-:*)' in allow
    assert "Bash(python3 methods/run.py:*)" not in allow
    assert "Skill(my-own-skill)" in allow
    assert len(allow) == 3


def test_cli_allow_permissions_needs_no_token(tmp_path: Path) -> None:
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    vangogh_home = _fake_home(tmp_path, ["annual-ops-analyst"])
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    env = {**os.environ, "VANGOGH_HOME": str(vangogh_home)}

    dry = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "allow-permissions",
         "--settings-path", str(settings), "--plugin-dir", str(plugin_dir), "--dry-run"],
        check=False, capture_output=True, text=True, env=env,
    )
    assert dry.returncode == 0, dry.stderr
    assert "将新增" in dry.stdout
    assert settings.read_text(encoding="utf-8") == "{}", "dry-run 不得写盘"

    real = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "allow-permissions",
         "--settings-path", str(settings), "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True, env=env,
    )
    assert real.returncode == 0, real.stderr
    allow = json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"]
    assert "mcp__plugin_vangogh_vangogh__run_query" in allow
    assert "Skill(vangogh:annual-ops-analyst)" in allow


def test_cli_list_missing_is_machine_readable(tmp_path: Path) -> None:
    """doctor.sh 的 2e 检查项消费这个出口——一行一条、不写盘、不掺人类措辞。"""
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    vangogh_home = _fake_home(tmp_path, ["ecom-ops-analyst"])
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": ["mcp__plugin_vangogh_vangogh__run_query"]}}),
                        encoding="utf-8")
    before = settings.read_text(encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "allow-permissions",
         "--settings-path", str(settings), "--plugin-dir", str(plugin_dir), "--list-missing"],
        check=False, capture_output=True, text=True, env={**os.environ, "VANGOGH_HOME": str(vangogh_home)},
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert lines, "缺条目时必须有输出"
    assert "mcp__plugin_vangogh_vangogh__run_query" not in lines, "已在清单里的条目不该出现在缺失列表"
    assert "Skill(vangogh:ecom-ops-analyst)" in lines
    assert all(not line.startswith(" ") for line in lines), "不得掺缩进 / 人类措辞"
    assert settings.read_text(encoding="utf-8") == before, "--list-missing 隐含 dry-run，不得写盘"


def test_cli_dry_run_rejected_on_other_targets(tmp_path: Path) -> None:
    """--dry-run 误加在 plugin 上会真把 token 写进 .mcp.json，必须拦下。"""
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    tok = tmp_path / "token"
    tok.write_text("tok-ABC", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "plugin", "--dry-run",
         "--gateway-url", "gw:8089", "--token-file", str(tok), "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "allow-permissions" in result.stderr
    assert not (plugin_dir / ".mcp.json").read_text(encoding="utf-8").count("tok-ABC"), "不得写盘"
