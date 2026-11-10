"""render_mcp_config.py 单测：桌面端把 MCP 配置烘焙成具体值。

核心保证：
- 渲染输出是**具体值**（不含 ${VAR}），否则桌面 App 仍注册失败；
- UTF-8 无 BOM、合法 JSON、0600 权限、幂等；
- settings 目标只合并 mcpServers.vangogh，保留其它项；
- token 缺失 / 网关地址缺失时报错退出，不写半成品。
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
    entry = mod.build_server_entry("http://gw:8089", "tok-XYZ")
    assert entry == {
        "type": "http",
        "url": "http://gw:8089/mcp/v1",
        "headers": {"Authorization": "Bearer tok-XYZ"},
    }
    # 不得残留任何 ${VAR}
    assert "${" not in json.dumps(entry)


def test_render_plugin_mcp_writes_concrete_no_bom_0600(tmp_path: Path) -> None:
    mod = load_module()
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    out = mod.render_plugin_mcp(plugin_dir, "http://gw:8089", "tok-XYZ")
    assert out == plugin_dir / ".mcp.json"

    raw = out.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "不得有 UTF-8 BOM"
    data = json.loads(raw.decode("utf-8"))
    assert data["mcpServers"]["vangogh"]["url"] == "http://gw:8089/mcp/v1"
    assert "${" not in raw.decode("utf-8"), "烘焙结果不得含 ${VAR} 模板"

    if os.name == "posix":
        mode = stat.S_IMODE(out.stat().st_mode)
        assert mode == 0o600, f"期望 0600，实际 {oct(mode)}"


def test_render_plugin_mcp_idempotent(tmp_path: Path) -> None:
    mod = load_module()
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    mod.render_plugin_mcp(plugin_dir, "http://gw:8089", "tok-XYZ")
    first = (plugin_dir / ".mcp.json").read_bytes()
    mod.render_plugin_mcp(plugin_dir, "http://gw:8089", "tok-XYZ")
    second = (plugin_dir / ".mcp.json").read_bytes()
    assert first == second


def test_render_settings_mcp_merges_preserving_others(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"theme": "dark", "mcpServers": {"other": {"type": "stdio"}}}),
        encoding="utf-8",
    )
    mod.render_settings_mcp(settings, "http://gw:8089", "tok-XYZ")
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["theme"] == "dark", "必须保留无关项"
    assert data["mcpServers"]["other"] == {"type": "stdio"}, "必须保留其它 server"
    assert data["mcpServers"]["vangogh"]["url"] == "http://gw:8089/mcp/v1"


def test_render_settings_refuses_corrupt_json(tmp_path: Path) -> None:
    mod = load_module()
    settings = tmp_path / "settings.json"
    settings.write_text("{not json", encoding="utf-8")
    try:
        mod.render_settings_mcp(settings, "http://gw:8089", "tok")
    except SystemExit:
        return
    raise AssertionError("损坏的 settings.json 应拒绝覆盖（SystemExit）")


def test_cli_missing_token_exits_nonzero(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text('{"name":"vangogh","version":"0.1.9"}', encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "plugin",
         "--gateway-url", "gw:8089",
         "--token-file", str(tmp_path / "no-token"),
         "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert "token" in result.stderr.lower()


def test_cli_plugin_target_end_to_end(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text('{"name":"vangogh","version":"0.1.9"}', encoding="utf-8")
    tok = tmp_path / "token"
    tok.write_text("tok-ABC", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "plugin",
         "--gateway-url", "10.0.0.9:8089",
         "--token-file", str(tok),
         "--plugin-dir", str(plugin_dir)],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads((plugin_dir / ".mcp.json").read_text(encoding="utf-8"))
    assert data["mcpServers"]["vangogh"]["url"] == "http://10.0.0.9:8089/mcp/v1"
    assert data["mcpServers"]["vangogh"]["headers"]["Authorization"] == "Bearer tok-ABC"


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
    (plugin_dir / "plugin.json").write_text('{"name":"vangogh","version":"0.1.13"}', encoding="utf-8")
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
    # _naming.json 的前缀去掉结尾 __ 即整 server 规则
    assert "mcp__plugin_vangogh_vangogh" in entries
    assert "mcp__vangogh" in entries
    assert not any(e.endswith("__") for e in entries), "permissions 规则不能带工具名分隔符"
    assert "Skill(vangogh:ask)" in entries
    assert "Bash(python3 methods/run.py:*)" in entries
    assert "Skill(ecom-ops-analyst)" in entries
    assert len(entries) == len(set(entries)), "条目应去重"


def test_collect_allow_entries_falls_back_without_naming_json(tmp_path: Path) -> None:
    # 源码树里没有 _naming.json，回退到 _shared/vangogh_mcp_naming.build_expected_prefixes
    mod = load_module()
    entries = mod.collect_allow_entries(_fake_plugin(tmp_path, naming=False), _fake_home(tmp_path, []))
    assert "mcp__plugin_vangogh_vangogh" in entries
    assert "mcp__vangogh" in entries


def test_collect_allow_entries_skips_broken_cache(tmp_path: Path) -> None:
    mod = load_module()
    vangogh_home = _fake_home(tmp_path, ["ecom-eda-bot"])
    (vangogh_home / "cache" / "broken.json").write_text("{not json", encoding="utf-8")
    (vangogh_home / "cache" / "noroleattr.json").write_text('{"version":"1"}', encoding="utf-8")
    entries = mod.collect_allow_entries(_fake_plugin(tmp_path, naming=True), vangogh_home)
    assert "Skill(ecom-eda-bot)" in entries
    assert not any("broken" in e or "noroleattr" in e for e in entries)


def test_run_method_entry_matches_session_start_command() -> None:
    """免审条目里的解释器必须和 session-start.sh 下发给模型的 $PYBIN 逐字相同。

    这是那条「Bash 规则靠字面前缀匹配」的连线：hooks 那句提示改了写法、或
    vangogh_detect_python 在非 Windows 上不再返回字面量 python3，这条免审就会静默失效
    （dry-run 看着正常，用户那边弹窗照旧），所以在这里把两边钉住。
    """
    hook = (REPO_ROOT / "plugins" / "claude-code" / "vangogh" / "hooks" / "session-start.sh").read_text(
        encoding="utf-8"
    )
    assert "$PYBIN" in hook and "methods/run.py" in hook, "session-start 的方法调用提示变了，免审条目要同步"
    compat = (REPO_ROOT / "plugins" / "_shared" / "windows_compat.sh").read_text(encoding="utf-8")
    assert "if ! vangogh_is_windows; then\n    echo python3" in compat, "非 Windows 的 $PYBIN 不再是 python3"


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
    assert "mcp__plugin_vangogh_vangogh" in allow
    assert "Skill(annual-ops-analyst)" in allow


def test_cli_list_missing_is_machine_readable(tmp_path: Path) -> None:
    """doctor.sh 的 2e 检查项消费这个出口——一行一条、不写盘、不掺人类措辞。"""
    plugin_dir = _fake_plugin(tmp_path, naming=True)
    vangogh_home = _fake_home(tmp_path, ["ecom-ops-analyst"])
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": ["mcp__vangogh"]}}), encoding="utf-8")
    before = settings.read_text(encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", "allow-permissions",
         "--settings-path", str(settings), "--plugin-dir", str(plugin_dir), "--list-missing"],
        check=False, capture_output=True, text=True, env={**os.environ, "VANGOGH_HOME": str(vangogh_home)},
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert lines, "缺条目时必须有输出"
    assert "mcp__vangogh" not in lines, "已在清单里的条目不该出现在缺失列表"
    assert "Skill(ecom-ops-analyst)" in lines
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
