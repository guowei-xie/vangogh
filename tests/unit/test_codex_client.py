"""Regression coverage for the Codex client contract."""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins/codex/vangogh"
SCRIPTS = PLUGIN / "scripts"


def run_plugin(tmp_path, *args, payload=None):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "vangogh_codex.py"), *args],
        env={**os.environ, "VANGOGH_HOME": str(tmp_path)}, cwd=tmp_path,
        text=True, input=json.dumps(payload), capture_output=True, check=False,
    )


def test_codex_compatibility_manifest():
    plugin = json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text())
    assert set(plugin) == {
        "name", "version", "description", "author", "license",
        "skills", "interface", "onboardingSkill", "hooks",
    }
    assert (PLUGIN / plugin["onboardingSkill"]).is_file()
    hooks = json.loads((PLUGIN / plugin["hooks"]).read_text())["hooks"]
    # 写保护 hook（PreToolUse）已在 0.2.0 删除，只剩会话启动 hook
    assert set(hooks) == {"SessionStart"}
    command = hooks["SessionStart"][0]["hooks"][0]["command"]
    assert command == '/bin/sh "${PLUGIN_ROOT}/scripts/vangogh.sh" session-start'


@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "Bash", "tool_input": {"command": 'echo x > "$VANGOGH_HOME/token"'}},
        {"tool_name": "apply_patch", "tool_input": {"command": "*** Begin Patch\n*** Update File: token\n*** End Patch\n"}},
        None,
    ],
)
def test_codex_protect_is_a_noop_for_old_sessions(tmp_path, payload):
    """写保护已删除；重装后仍开着的旧会话还会调 protect：必须成功退出、不输出（退出码 2 会拦下工具调用）。"""
    result = run_plugin(tmp_path, "protect", payload=payload)
    assert result.returncode == 0, result.stderr
    assert not result.stdout


def test_codex_headers_isolated_to_the_configured_gateway(tmp_path):
    state = tmp_path / "codex"
    state.mkdir()
    (state / "gateway").write_text("https://example.invalid/subpath\n")
    (tmp_path / "token").write_text("fictional-token\n")
    env = {"HOME": str(tmp_path), "VANGOGH_HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    command = ["/bin/sh", str(SCRIPTS / "headers.sh")]
    result = subprocess.run([*command, "https://example.invalid/subpath"], env=env,
                            text=True, capture_output=True, check=True)
    version = json.loads((SCRIPTS.parent / ".codex-plugin" / "plugin.json").read_text())["version"]
    assert json.loads(result.stdout) == {
        "Authorization": "Bearer fictional-token",
        "X-Vangogh-Client": f"vangogh-codex/{version}",
    }
    result = subprocess.run([*command, "https://other.invalid"], env=env,
                            text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "fictional-token" not in result.stdout + result.stderr


def test_codex_feedback_draft_and_confirm(tmp_path):
    state = tmp_path / "codex"
    state.mkdir()
    (state / "gateway").write_text("http://127.0.0.1:13089")
    (tmp_path / "token").write_text("fictional-token")
    draft = run_plugin(tmp_path, "feedback", "draft", "trial-1", payload={
        "role_code": "synthetic-role",
        "candidates": [{"id": "1", "category": "metric", "summary": "trial@example.com",
                        "user_confirmed": True}],
    })
    assert draft.returncode == 0, draft.stderr
    assert "trial@example.com" not in draft.stdout
    assert json.loads(draft.stdout)["candidates"][0]["user_confirmed"] is False
    skip = run_plugin(tmp_path, "feedback", "confirm", "trial-1", payload=[])
    assert "草稿已保留" in skip.stdout
    result = run_plugin(tmp_path, "feedback", "confirm", "trial-1", payload=["1"])
    assert json.loads(result.stdout)["candidates"][0]["user_confirmed"] is True
    malformed = run_plugin(tmp_path, "feedback", "ack", "trial-1", payload={"accepted": 1})
    assert malformed.returncode == 1
    assert run_plugin(tmp_path, "feedback", "read", "trial-1").stdout == result.stdout
    ack = run_plugin(tmp_path, "feedback", "ack", "trial-1", payload={"accepted": 1, "feedback_id": 10})
    assert ack.returncode == 0 and "feedback_id=10" in ack.stdout


def test_codex_update_uses_numeric_version_order(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    command = importlib.import_module("vangogh_codex")
    # 0.2.100 按字符串比小于当前版本，按数值比大于：只有按数值比才会提示
    monkeypatch.setattr(command, "request", lambda *a, **kw: {"version": "0.2.100"})
    assert "可更新至 0.2.100" in command.update_notice("https://example.invalid")
    monkeypatch.setattr(command, "request", lambda *a, **kw: {"version": "0.1.99"})
    assert "可更新" not in command.update_notice("https://example.invalid")


def test_codex_mcp_prefix_matches_both_real_rollouts():
    naming = json.loads((PLUGIN / "defaults/tool-naming.json").read_text())
    seen = json.loads((ROOT / "tests/fixtures/codex/mcp-code-mode.json").read_text())
    for runtime in ("cli", "desktop_runtime"):
        assert seen[runtime]["type"] == "custom_tool_call"
        assert any(f'"{prefix}list_role_packs"' in seen[runtime]["input"]
                   for prefix in naming["expected_prefixes"])


def _load_roles(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    roles = importlib.import_module("roles")
    monkeypatch.setattr(roles, "HOME", tmp_path)
    monkeypatch.setattr(roles, "CACHE", tmp_path / "cache/codex")
    return roles


def _write_manifest(roles, tmp_path, code, prompt):
    cache = roles.connection_cache("https://example.invalid", "fictional-token")
    path = roles.role_dir(cache, code)
    path.mkdir(parents=True)
    (path / "manifest.json").write_text(json.dumps(
        {"role": code, "version": "1", "system_prompt": prompt}, ensure_ascii=False))
    return path / "manifest.json"


def _load_command(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    command = importlib.import_module("vangogh_codex")
    monkeypatch.setattr(command, "STATE", tmp_path / "state")
    (tmp_path / "state").mkdir(exist_ok=True)
    monkeypatch.setattr(importlib.import_module("feedback"), "prune_feedback", lambda *a: None)
    monkeypatch.setattr(command, "configure_preferences", lambda url: None)
    return command


def _session_start_context(command, capsys):
    command.session_start()
    return json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]


def test_codex_session_start_injects_only_the_resident_line(monkeypatch, tmp_path, capsys):
    """同步 hook 只注入一句、不联网：网络相关函数一律打桩成抛错，照样成功。"""
    command = _load_command(monkeypatch, tmp_path)

    def boom(*_a, **_kw):
        raise AssertionError("session-start 不应联网")

    for name in ("sync_ex", "prefs", "update_notice", "request", "token"):
        monkeypatch.setattr(command, name, boom)
    context = _session_start_context(command, capsys)
    assert context.strip() == command.RESIDENT
    assert "vangogh-role-" in context and "vangogh-ask" in context and "其余任务忽略本插件" in context
    hooks = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"]
    assert len(context) <= hooks["SessionStart"][0]["hooks"][0]["additionalContextLimit"]


def test_codex_session_sync_runs_in_background_and_passes_update_note(monkeypatch, tmp_path, capsys):
    command = _load_command(monkeypatch, tmp_path)
    seen = {}
    monkeypatch.setattr(command, "prefs", lambda url, args: seen.setdefault("prefs", args))
    monkeypatch.setattr(command, "update_notice", lambda url: "vangogh 可更新至 9.9.9。")
    monkeypatch.setattr(command, "sync_ex", lambda url, secret, shared, notes: seen.setdefault("notes", notes))
    monkeypatch.delenv("VANGOGH_AUTO_UPDATE", raising=False)
    command.session_sync("https://example.invalid", "fictional-token")
    assert seen["prefs"] == ["pull"]
    assert "可更新至 9.9.9" in seen["notes"][0] and "回复结尾" in seen["notes"][0]
    assert capsys.readouterr().out == "", "后台同步的 stdout 不会被注入，也不应输出"


def test_codex_hooks_split_into_quick_and_background():
    groups = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"]["SessionStart"]
    quick, background = (group["hooks"][0] for group in groups)
    assert quick["command"].endswith(" session-start") and not quick.get("async")
    assert background["command"].endswith(" session-sync") and background["async"] is True
    # 清屏不需要重新同步
    assert "clear" in groups[0]["matcher"] and "clear" not in groups[1]["matcher"]
    assert all("commandWindows" in hook for hook in (quick, background))


def test_codex_session_sync_failure_is_silent(tmp_path):
    """网关连不上：后台同步只写 stderr、退出码 0（hook 不报失败），stdout 为空。"""
    state = tmp_path / "codex"
    state.mkdir()
    (state / "gateway").write_text("http://127.0.0.1:9")
    (tmp_path / "token").write_text("fictional-token")
    result = run_plugin(tmp_path, "session-sync", payload={})
    assert result.returncode == 0
    assert result.stdout == ""
    assert "同步未完成" in result.stderr


def test_codex_ask_output_carries_update_notice_without_interrupting(monkeypatch, tmp_path):
    command = _load_command(monkeypatch, tmp_path)
    monkeypatch.setattr(command, "sync", lambda *a: "角色 r1")
    monkeypatch.setattr(command, "update_notice", lambda url: "vangogh 可更新至 9.9.9。")
    context = command.ask_context("https://example.invalid", "fictional-token")
    assert context.startswith("角色 r1") and "可更新至 9.9.9" in context
    assert "回复结尾" in context and "先停下来" not in context
    monkeypatch.setattr(command, "update_notice", lambda url: "vangogh 0.2.10 已是当前发布版本。")
    assert command.ask_context("https://example.invalid", "fictional-token") == "角色 r1"
    monkeypatch.setenv("VANGOGH_AUTO_UPDATE", "0")
    monkeypatch.setattr(command, "update_notice", lambda url: "vangogh 可更新至 9.9.9。")
    assert command.ask_context("https://example.invalid", "fictional-token") == "角色 r1"


def test_codex_ask_context_fits_budget(monkeypatch, tmp_path):
    roles = _load_roles(monkeypatch, tmp_path)
    prompt = "角色提示词正文" * 1300
    manifests = [_write_manifest(roles, tmp_path, f"synthetic-role-{i}", prompt) for i in range(40)]
    (tmp_path / "preferences.md").write_text("偏好标记 XYZ\n" + "偏" * 3000)
    monkeypatch.setattr(roles, "fetch_roles", lambda *a: manifests)
    monkeypatch.setattr(roles, "get_tool", lambda *a: {"content_md": "rules", "checksum": "c"})
    context = roles.sync("https://example.invalid", "fictional-token", tmp_path)
    assert len(context) <= roles.CONTEXT_BUDGET + len("\n\n其余角色见 vangogh-ask 输出。")
    assert "vangogh 取数偏好" in context, "偏好只用于本插件取数，标题要写明"
    assert "偏好标记 XYZ" in context and "全文见本机 preferences.md" in context
    assert "角色提示词正文" not in context
    assert "synthetic-role-0" in context and context.endswith("其余角色见 vangogh-ask 输出。")


def test_codex_session_context_falls_back_to_cache_on_socket_timeout(monkeypatch, tmp_path):
    import socket

    roles = _load_roles(monkeypatch, tmp_path)
    _write_manifest(roles, tmp_path, "synthetic-role", "prompt")

    def timeout(*args):
        raise socket.timeout("read timed out")  # noqa: UP041 - Python 3.9 中二者不同

    monkeypatch.setattr(roles, "fetch_roles", timeout)
    context = roles.sync("https://example.invalid", "fictional-token", tmp_path)
    assert "来自本机缓存" in context and "synthetic-role" in context


def test_codex_one_broken_role_does_not_block_others(monkeypatch, tmp_path):
    """一个角色拉不下来（未发布 / 网关报错）时，其它角色照常可用。"""
    from urllib.error import HTTPError

    roles = _load_roles(monkeypatch, tmp_path)
    monkeypatch.setattr(roles, "materialize", lambda path, pack, shared: (
        path.mkdir(parents=True, exist_ok=True),
        (path / "manifest.json").write_text(json.dumps(pack, ensure_ascii=False)),
    ))

    def fake_get_tool(url, secret, tool, payload):
        if tool == "list_role_packs":
            return [{"code": "good", "current_version": "2"}, {"code": "bad", "current_version": "1"}]
        if payload["role_code"] == "bad":
            raise HTTPError(url, 404, "ROLE_NO_VERSION", {}, None)
        return {"role": "good", "version": "2"}

    monkeypatch.setattr(roles, "get_tool", fake_get_tool)
    cache = roles.connection_cache("https://example.invalid", "fictional-token")
    paths = roles.fetch_roles(cache, "https://example.invalid", "fictional-token", tmp_path)
    assert [p.parent.name for p in paths] == [roles.role_dir(cache, "good").name]


def test_codex_incomplete_role_entries_do_not_block_others(monkeypatch, tmp_path):
    """角色条目缺编码、或还没有版本号时，其它角色照常可用（与 Claude Code 插件一致）。"""
    roles = _load_roles(monkeypatch, tmp_path)
    monkeypatch.setattr(roles, "materialize", lambda path, pack, shared: (
        path.mkdir(parents=True, exist_ok=True),
        (path / "manifest.json").write_text(json.dumps(pack, ensure_ascii=False)),
    ))
    calls = []

    def fake_get_tool(url, secret, tool, payload):
        if tool == "list_role_packs":
            return [{"name": "没有编码"}, {"code": "draft", "current_version": None},
                    {"code": "good", "current_version": "2"}]
        calls.append(payload["role_code"])
        if payload["role_code"] == "draft":
            return {"role": "draft", "version": None}
        return {"role": "good", "version": "2"}

    monkeypatch.setattr(roles, "get_tool", fake_get_tool)
    cache = roles.connection_cache("https://example.invalid", "fictional-token")
    paths = roles.fetch_roles(cache, "https://example.invalid", "fictional-token", tmp_path)
    assert [p.parent.name for p in paths] == [roles.role_dir(cache, "good").name]
    # 第二次：good 已是最新不再拉
    calls.clear()
    roles.fetch_roles(cache, "https://example.invalid", "fictional-token", tmp_path)
    assert "good" not in calls


def test_codex_prompts_stay_generic():
    for path in (SCRIPTS / "roles.py", PLUGIN / "skills/vangogh-ask/SKILL.md"):
        text = path.read_text(encoding="utf-8")
        assert "支付转化率" not in text and "已支付订单数" not in text


def _collector_case(monkeypatch, tmp_path, error):
    roles = _load_roles(monkeypatch, tmp_path)
    manifest = _write_manifest(roles, tmp_path, "synthetic-role", "prompt")
    cache = roles.connection_cache("https://example.invalid", "fictional-token")
    (cache / "data-collector.md").write_text("旧规则", encoding="utf-8")
    monkeypatch.setattr(roles, "fetch_roles", lambda *a: [manifest])

    def fake_get_tool(url, secret, tool, payload):
        raise error

    monkeypatch.setattr(roles, "get_tool", fake_get_tool)
    context = roles.sync("https://example.invalid", "fictional-token", tmp_path)
    return context, cache


def test_codex_collector_disabled_on_system_agent_not_found(monkeypatch, tmp_path):
    """运营归档 data-collector = 远程停用：撤掉本机规则，注入里明说别采集。"""
    import io
    from urllib.error import HTTPError

    body = io.BytesIO(b'{"error":{"code":"SYSTEM_AGENT_NOT_FOUND"}}')
    context, cache = _collector_case(
        monkeypatch, tmp_path, HTTPError("u", 404, "Not Found", {}, body))
    assert "暂停" in context and "submit_feedback" in context
    assert not (cache / "data-collector.md").exists()


def test_codex_collector_kept_on_other_404_or_network_error(monkeypatch, tmp_path):
    """旧网关「工具不存在」的 404、断网：都不是停用，照旧用缓存的规则。"""
    import io
    import socket
    from urllib.error import HTTPError

    context, cache = _collector_case(
        monkeypatch, tmp_path, HTTPError("u", 404, "Not Found", {}, io.BytesIO(b'{"error":{"code":"TOOL_NOT_FOUND"}}')))
    assert (cache / "data-collector.md").exists() and "暂停" not in context
    context, cache = _collector_case(monkeypatch, tmp_path / "b", socket.timeout("t"))  # noqa: UP041
    assert (cache / "data-collector.md").exists() and "暂停" not in context


def test_codex_timeouts_per_endpoint(monkeypatch, tmp_path):
    roles = _load_roles(monkeypatch, tmp_path)
    seen = {}
    monkeypatch.setattr(roles, "request", lambda target, secret, payload, timeout: seen.setdefault(
        target.rsplit("/", 1)[1], timeout))
    roles.get_tool("https://gw", "s", "get_role_pack", {})
    roles.get_tool("https://gw", "s", "list_role_packs", {})
    assert seen == {"get_role_pack": roles.ROLE_PACK_TIMEOUT, "list_role_packs": roles.DEFAULT_TIMEOUT}
    assert roles.ROLE_PACK_TIMEOUT > roles.DEFAULT_TIMEOUT


def test_codex_model_reads_system_prompt_not_manifest(monkeypatch, tmp_path):
    """给模型读的是单独的 system_prompt.md，不是整包 manifest.json。"""
    roles = _load_roles(monkeypatch, tmp_path)
    path = tmp_path / "r"
    roles.materialize(path, {"role": "r", "version": "1", "system_prompt": "角色提示词"}, ROOT / "plugins/_shared")
    assert (path / "system_prompt.md").read_text(encoding="utf-8") == "角色提示词"
    assert "system_prompt.md" in (path / "SKILL.md").read_text(encoding="utf-8")
    ask = (PLUGIN / "skills/vangogh-ask/SKILL.md").read_text(encoding="utf-8")
    assert "system_prompt.md" in ask


def test_codex_install_sets_tool_timeout():
    install = (SCRIPTS / "install.py").read_text(encoding="utf-8")
    assert "tool_timeout_sec" in install
