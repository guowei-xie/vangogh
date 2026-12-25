"""_shared/sync_pref.py：偏好同步判定规则（一边为空直接同步 / 只一边改过用改过的 / 两边都改才分歧）。

用一个内存里的假网关替换 ``_call``，语义与 mcp_handlers.get_preference / put_preference 对齐。
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE = REPO_ROOT / "plugins" / "_shared" / "sync_pref.py"
TEMPLATE = (REPO_ROOT / "plugins" / "claude-code" / "vangogh" / "defaults" / "preferences.md").read_text(
    encoding="utf-8"
)


def _h(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class FakeGateway:
    def __init__(self, content: str = "", version: int = 0) -> None:
        self.content = content
        self.version = version
        self.puts: list[dict] = []
        self.down = False

    def __call__(self, tool: str, body: dict, timeout: float = 10.0):
        if self.down:
            return 0, {"error": {"code": "NETWORK_ERROR"}}
        if tool == "get_preference":
            if self.version == 0 and not self.content:
                return 200, {"status": "empty", "version": 0, "content": "", "hash": "", "sync_enabled": True}
            if body.get("local_version") == self.version:
                return 200, {"status": "not_modified", "version": self.version, "sync_enabled": True}
            return 200, {"status": "ok", "version": self.version, "content": self.content,
                         "hash": _h(self.content), "sync_enabled": True}
        if tool == "put_preference":
            self.puts.append(body)
            if _h(body["content"]) == _h(self.content):
                return 200, {"status": "unchanged", "version": self.version, "hash": _h(self.content)}
            if body["base_version"] != self.version:
                return 422, {"error": {"code": "PREF_CONFLICT", "details": {"server_version": self.version}}}
            self.content = body["content"]
            self.version += 1
            return 200, {"status": "ok", "version": self.version, "hash": _h(self.content)}
        raise AssertionError(tool)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    spec = importlib.util.spec_from_file_location("sync_pref_under_test", MODULE)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    monkeypatch.setenv("VANGOGH_HOME", str(tmp_path))
    gw = FakeGateway()
    monkeypatch.setattr(mod, "_call", gw)
    return mod, gw, tmp_path


def _meta(home: Path) -> dict:
    return json.loads((home / "preferences.meta.json").read_text(encoding="utf-8"))


def test_template_counts_as_empty(env) -> None:
    mod, _gw, _home = env
    assert mod.is_effectively_empty(TEMPLATE)
    assert mod.is_effectively_empty("")
    assert not mod.is_effectively_empty(TEMPLATE + "- 渠道默认按 source_id\n")


def test_first_sync_server_empty_pushes_local(env) -> None:
    mod, gw, home = env
    (home / "preferences.md").write_text("- 先看趋势\n", encoding="utf-8")
    assert mod.main(["x", "pull"]) == 0
    assert gw.content == "- 先看趋势\n" and gw.version == 1
    assert _meta(home)["hash"] == _h("- 先看趋势\n")


def test_first_sync_local_template_takes_server(env) -> None:
    mod, gw, home = env
    gw.content, gw.version = "- 服务端偏好\n", 3
    (home / "preferences.md").write_text(TEMPLATE, encoding="utf-8")
    assert mod.main(["x", "pull"]) == 0
    assert (home / "preferences.md").read_text(encoding="utf-8") == "- 服务端偏好\n"
    assert not (home / "preferences.bak.md").exists(), "模板不值得备份"
    assert gw.puts == []


def test_first_sync_identical_is_in_sync(env) -> None:
    mod, gw, home = env
    gw.content, gw.version = "- 同一份\n", 2
    (home / "preferences.md").write_text("- 同一份\n", encoding="utf-8")
    assert mod.main(["x", "pull"]) == 0
    assert _meta(home)["version"] == 2 and "last_conflict_remote_path" not in _meta(home)


def test_both_changed_is_divergence_with_single_remote_copy(env) -> None:
    mod, gw, home = env
    gw.content, gw.version = "- 服务端写的\n", 2
    (home / "preferences.md").write_text("- 本地写的\n", encoding="utf-8")
    assert mod.main(["x", "pull"]) == mod.EXIT_DIVERGED
    assert (home / "preferences.md").read_text(encoding="utf-8") == "- 本地写的\n", "分歧时不得覆盖本地"
    assert (home / "preferences.remote.md").read_text(encoding="utf-8") == "- 服务端写的\n"
    assert _meta(home)["last_conflict_remote_path"].endswith("preferences.remote.md")
    # 再拉一次也只有一份副本
    assert mod.main(["x", "pull"]) == mod.EXIT_DIVERGED
    assert len(list(home.glob("preferences.remote*"))) == 1


def test_only_server_changed_adopts_server_with_one_backup(env) -> None:
    mod, gw, home = env
    gw.content, gw.version = "- v1\n", 1
    (home / "preferences.md").write_text("- v1\n", encoding="utf-8")
    mod.main(["x", "pull"])
    gw.content, gw.version = "- v2\n", 2
    assert mod.main(["x", "pull"]) == 0
    assert (home / "preferences.md").read_text(encoding="utf-8") == "- v2\n"
    assert (home / "preferences.bak.md").read_text(encoding="utf-8") == "- v1\n"


def test_only_local_changed_pushes(env) -> None:
    mod, gw, home = env
    gw.content, gw.version = "- v1\n", 1
    (home / "preferences.md").write_text("- v1\n", encoding="utf-8")
    mod.main(["x", "pull"])
    (home / "preferences.md").write_text("- v1\n- 本地新增\n", encoding="utf-8")
    assert mod.main(["x", "pull"]) == 0
    assert gw.content == "- v1\n- 本地新增\n" and gw.version == 2


def test_resolve_merged_writes_both_sides(env, monkeypatch) -> None:
    mod, gw, home = env
    gw.content, gw.version = "- 服务端写的\n", 2
    (home / "preferences.md").write_text("- 本地写的\n", encoding="utf-8")
    mod.main(["x", "pull"])
    monkeypatch.setattr("sys.stdin", io.StringIO("- 本地写的\n- 服务端写的"))
    assert mod.main(["x", "resolve", "merged"]) == 0
    merged = "- 本地写的\n- 服务端写的\n"
    assert gw.content == merged and (home / "preferences.md").read_text(encoding="utf-8") == merged
    assert not (home / "preferences.remote.md").exists()
    assert "last_conflict_remote_path" not in _meta(home)
    assert (home / "preferences.bak.md").read_text(encoding="utf-8") == "- 本地写的\n"


def test_resolve_rejects_too_large(env, monkeypatch) -> None:
    mod, gw, home = env
    gw.content, gw.version = "- a\n", 1
    monkeypatch.setattr("sys.stdin", io.StringIO("字" * (mod.PREF_MAX_CHARS + 1)))
    assert mod.main(["x", "resolve", "merged"]) == mod.EXIT_TOO_LARGE
    assert gw.puts == []


def test_push_refuses_too_large(env) -> None:
    mod, gw, home = env
    (home / "preferences.md").write_text("字" * (mod.PREF_MAX_CHARS + 1), encoding="utf-8")
    assert mod.main(["x", "push"]) == mod.EXIT_TOO_LARGE
    assert gw.puts == []


def test_push_blocked_while_diverged(env) -> None:
    mod, gw, home = env
    gw.content, gw.version = "- 服务端\n", 2
    (home / "preferences.md").write_text("- 本地\n", encoding="utf-8")
    mod.main(["x", "pull"])
    assert mod.main(["x", "push"]) == mod.EXIT_DIVERGED
    assert gw.puts == []


def test_cleanup_legacy_backups_keeps_latest_local(env) -> None:
    mod, gw, home = env
    gw.down = True
    for i in range(5):
        (home / f"preferences.remote-2026063{i}-120000.md").write_text("r", encoding="utf-8")
    (home / "preferences.local-20260101-000000.md").write_text("old", encoding="utf-8")
    (home / "preferences.local-20260202-000000.md").write_text("newest", encoding="utf-8")
    (home / "preferences.md").write_text("- x\n", encoding="utf-8")
    assert mod.main(["x", "pull"]) == 0
    assert not list(home.glob("preferences.remote-*")) and not list(home.glob("preferences.local-*"))
    assert (home / "preferences.bak.md").read_text(encoding="utf-8") == "newest"
    assert (home / "preferences.md").exists()


def test_network_down_leaves_local_untouched(env) -> None:
    mod, gw, home = env
    gw.down = True
    (home / "preferences.md").write_text("- 本地\n", encoding="utf-8")
    assert mod.main(["x", "pull"]) == 0
    assert (home / "preferences.md").read_text(encoding="utf-8") == "- 本地\n"


def test_set_replaces_and_pushes(env, monkeypatch) -> None:
    mod, gw, home = env
    gw.content, gw.version = "- v1\n", 1
    (home / "preferences.md").write_text("- v1\n", encoding="utf-8")
    mod.main(["x", "pull"])
    monkeypatch.setattr("sys.stdin", io.StringIO("- v1\n- 新加一条"))
    assert mod.main(["x", "set"]) == 0
    assert gw.content == "- v1\n- 新加一条\n"
    assert (home / "preferences.bak.md").read_text(encoding="utf-8") == "- v1\n"


def test_deleted_local_file_is_restored_from_server(env) -> None:
    """同步过之后本地文件被删、钩子重建了默认模板：要能把服务端的内容拉回来。"""
    mod, gw, home = env
    real = TEMPLATE + "- 渠道默认按 source_id\n"
    gw.content, gw.version = real, 3
    (home / "preferences.md").write_text(real, encoding="utf-8")
    assert mod.main(["sync_pref", "pull"]) == 0 and _meta(home)["version"] == 3
    (home / "preferences.md").write_text(TEMPLATE, encoding="utf-8")  # 钩子重建的默认模板
    assert mod.main(["sync_pref", "pull"]) == 0
    assert (home / "preferences.md").read_text(encoding="utf-8") == real
    assert not gw.puts, "默认模板不能被推上去覆盖服务端"


def test_meta_and_migrated_backup_are_private(env) -> None:
    mod, gw, home = env
    legacy = home / "preferences.local-20260101-000000.md"
    legacy.write_text("旧内容", encoding="utf-8")
    legacy.chmod(0o644)
    mod.cleanup_legacy_backups(home)
    gw.content, gw.version = TEMPLATE + "- a\n", 1
    mod.main(["sync_pref", "pull"])
    for name in ("preferences.bak.md", "preferences.meta.json", "preferences.md"):
        assert (home / name).stat().st_mode & 0o777 == 0o600, name


def test_injectable_strips_examples_and_markers(env) -> None:
    mod, _gw, _home = env
    assert mod.injectable(TEMPLATE) == ""
    mixed = (
        TEMPLATE
        + "\n<!-- appended by data-collector @ 2026-08-07T14:32:06+08:00 -->\n"
        + "## 跨期对比口径\n- 渠道结构维统一用 channel_code\n\n\n## 空小节\n"
    )
    out = mod.injectable(mixed)
    assert "例：" not in out and "appended by" not in out
    # 没有正文的小节标题不留；有正文的小节连同上级标题保留
    assert "## 默认口径" not in out and "## 空小节" not in out
    assert out == "# 我的使用偏好\n\n## 跨期对比口径\n- 渠道结构维统一用 channel_code"
    assert mod.count_appended_blocks(mixed) == 1
    # 用户自己写的内容原样保留
    own = "## 默认口径\n- 复购率不剔退款\n\n## 不要做的事\n- 不要主动给结论"
    assert mod.injectable(own) == own


def test_prefs_enabled_defaults_on_and_only_explicit_false_disables(env) -> None:
    mod, _gw, home = env
    assert mod.prefs_enabled(home)
    (home / mod.TUNE_STATE).write_text("{not json", encoding="utf-8")
    assert mod.prefs_enabled(home)
    (home / mod.TUNE_STATE).write_text(json.dumps({"last_tuned_at": "x"}), encoding="utf-8")
    assert mod.prefs_enabled(home)
    (home / mod.TUNE_STATE).write_text(json.dumps({"enabled": False}), encoding="utf-8")
    assert not mod.prefs_enabled(home)


def test_disabled_prefs_skip_pull_push_and_set_stays_local(env, monkeypatch) -> None:
    mod, gw, home = env
    monkeypatch.setattr(mod, "_SWITCH_HERE", True)  # 和 pref_tune.py 装在一起（Claude Code）
    (home / mod.TUNE_STATE).write_text(json.dumps({"enabled": False}), encoding="utf-8")
    (home / "preferences.md").write_text("- 先看趋势\n", encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(mod, "_call", lambda tool, body, timeout=10.0: calls.append(tool) or gw(tool, body))

    assert mod.cmd_pull(None) == mod.EXIT_OK
    assert mod.cmd_push(None) == mod.EXIT_OK
    monkeypatch.setattr("sys.stdin", io.StringIO("- 新偏好\n"))
    assert mod.cmd_set(type("A", (), {"file": ""})()) == mod.EXIT_OK

    assert calls == [] and gw.puts == []
    assert (home / "preferences.md").read_text(encoding="utf-8") == "- 新偏好\n"


def test_empty_check_and_injection_share_one_rule(env) -> None:
    """「算不算有内容」只有 injectable 一个定义：两处判断不会得出相反结论。"""
    mod, _gw, _home = env
    # 没有空格的 # 开头是用户写的正文，不是标题
    assert not mod.is_effectively_empty("## 默认口径\n#剔除退费\n")
    # 只剩追加标记和空标题：没有内容
    assert mod.is_effectively_empty("<!-- appended by data-collector @ 2026-08-07T14:32:06+08:00 -->\n## 口径\n")
    for text in (TEMPLATE, "", "- 先看趋势\n", TEMPLATE + "- 渠道默认按 source_id\n"):
        assert mod.is_effectively_empty(text) == (mod.injectable(text) == "")


def test_disabled_prefs_block_diff_and_resolve(env, monkeypatch) -> None:
    mod, gw, home = env
    monkeypatch.setattr(mod, "_SWITCH_HERE", True)  # 和 pref_tune.py 装在一起（Claude Code）
    gw.content, gw.version = "- 服务端\n", 3
    (home / mod.TUNE_STATE).write_text(json.dumps({"enabled": False}), encoding="utf-8")
    (home / "preferences.md").write_text("- 本地\n", encoding="utf-8")
    assert mod.main(["x", "diff"]) == mod.EXIT_OK
    assert mod.main(["x", "resolve", "local"]) == mod.EXIT_OK
    assert gw.puts == [] and gw.content == "- 服务端\n"
    assert (home / "preferences.md").read_text(encoding="utf-8") == "- 本地\n"


def test_switch_does_not_stop_sync_where_pref_tune_is_absent(env, monkeypatch) -> None:
    """Codex 插件没有总开关：用户在 Claude Code 关掉偏好，不能把 Codex 的同步一起停掉。"""
    mod, gw, home = env
    monkeypatch.setattr(mod, "_SWITCH_HERE", False)
    (home / mod.TUNE_STATE).write_text(json.dumps({"enabled": False}), encoding="utf-8")
    (home / "preferences.md").write_text("- 先看趋势\n", encoding="utf-8")
    assert mod.cmd_push(None) == mod.EXIT_OK
    assert gw.puts
