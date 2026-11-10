from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = REPO_ROOT / "plugins" / "codex" / "vangogh"
PLUGIN_JSON = PLUGIN_ROOT / ".codex-plugin" / "plugin.json"


def test_codex_default_prompt_limit() -> None:
    data = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    prompts = data["interface"]["defaultPrompt"]

    assert len(prompts) <= 3
    assert any("ask" in prompt for prompt in prompts)
    assert any("collect" in prompt for prompt in prompts)
    assert any("doctor" in prompt for prompt in prompts)


def test_codex_manifest_uses_desktop_accepted_fields() -> None:
    data = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))

    assert "hooks" not in data
    assert data["skills"] == "./skills/"
    assert data["mcpServers"] == "./.mcp.json"
    assert (PLUGIN_ROOT / ".mcp.json").is_file()


def test_codex_bundled_hooks_layout() -> None:
    hooks_json = PLUGIN_ROOT / "hooks.json"
    data = json.loads(hooks_json.read_text(encoding="utf-8"))
    hooks = data["hooks"]

    # data-collector 已 agent 化，不再有 Stop hook；防止误加回来
    assert "Stop" not in hooks

    for event in ("SessionStart", "PreToolUse"):
        assert event in hooks
        assert isinstance(hooks[event], list) and hooks[event]
        for entry in hooks[event]:
            inner = entry.get("hooks")
            assert isinstance(inner, list) and inner
            for hook in inner:
                command = hook.get("command", "")
                assert hook.get("type") == "command"
                assert command.startswith("./hooks/")
                assert (PLUGIN_ROOT / command.removeprefix("./")).is_file()


def test_codex_core_skills_exist() -> None:
    for skill in ("ask", "collect", "doctor"):
        assert (PLUGIN_ROOT / "skills" / skill / "SKILL.md").is_file()
