"""scripts/pref_tune.py：偏好梳理（/vangogh:prefs-tune）的素材与状态。

- context：按现状选流程（空 → init；有内容 → review+suggest；关闭 → disabled）
- usage：服务端使用摘要；旧服务端 / 断网时降级成一句说明，退出码仍为 0
- transcripts：只留用过 vangogh 的会话里用户亲手输入的话
- reminder：按状态提醒、7 天节流、空偏好最多 3 次、关闭后不提
- 总开关：append_pref 拒写、data-collector 本机命令段改口
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN = REPO_ROOT / "plugins" / "claude-code" / "vangogh"
TEMPLATE = (PLUGIN / "defaults" / "preferences.md").read_text(encoding="utf-8")
TOOL = "mcp__plugin_vangogh_vangogh__run_query"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=timezone(timedelta(hours=8)))


@pytest.fixture()
def tune(tmp_path: Path, monkeypatch):
    spec = importlib.util.spec_from_file_location("pref_tune_under_test", PLUGIN / "scripts" / "pref_tune.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    home = tmp_path / "vangogh"
    (home / "cache").mkdir(parents=True)
    monkeypatch.setenv("VANGOGH_HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.delenv("VANGOGH_PLUGIN_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    return mod, home


def _state(home: Path) -> dict:
    return json.loads((home / "preferences.tune.json").read_text(encoding="utf-8"))


def _switch(mod, home: Path) -> str:
    return mod.switch_label(mod.sync_pref.read_tune_state(home))


def _prefs(home: Path, text: str) -> None:
    (home / "preferences.md").write_text(text, encoding="utf-8")


def _block(i: int) -> str:
    return f"\n<!-- appended by data-collector @ 2026-11-0{i}T10:00:00+08:00 -->\n## 口径 {i}\n- 第 {i} 条\n"


# ---- context -------------------------------------------------------------------

def _context(mod, capsys, mode: str = "") -> str:
    assert mod.main(["pref_tune", "context", *(["--mode", mode] if mode else [])]) == 0
    return capsys.readouterr().out


def test_context_mode_init_for_template(tune, capsys) -> None:
    mod, home = tune
    _prefs(home, TEMPLATE)
    out = _context(mod, capsys)
    assert "开关：未决定" in out and "本次流程：init" in out
    assert "内容：空" in out
    # 没内容可梳理：指定 review 也走 init
    assert "本次流程：init" in _context(mod, capsys, "review")


def test_context_counts_appended_blocks_and_duplicate_sections(tune, capsys) -> None:
    mod, home = tune
    _prefs(home, TEMPLATE + _block(1) + _block(2).replace("口径 2", "口径 1"))
    (home / "cache" / "ecom-ops-analyst.json").write_text(
        json.dumps({"role": "ecom-ops-analyst", "description": "电商经营诊断"}), encoding="utf-8")
    (home / "cache" / "broken.json").write_text("{", encoding="utf-8")
    out = _context(mod, capsys)
    assert "本次流程：review+suggest" in out
    assert "自动追加块：2 个" in out
    assert "重名小节：口径 1" in out
    assert "- ecom-ops-analyst：电商经营诊断" in out
    assert "## 当前全文" in out and "第 1 条" in out
    assert "本次流程：suggest（用户指定 suggest）" in _context(mod, capsys, "suggest")


def test_context_disabled_overrides_requested_mode(tune, capsys) -> None:
    mod, home = tune
    _prefs(home, "- 先看趋势\n")
    assert mod.main(["pref_tune", "disable"]) == 0
    capsys.readouterr()
    out = _context(mod, capsys, "suggest")
    assert "开关：关闭" in out and "本次流程：disabled" in out


def test_context_lists_role_skill_references(tune, capsys, tmp_path, monkeypatch) -> None:
    mod, home = tune
    plugin = tmp_path / "plugin"
    (plugin / "skills" / "vangogh-role-fin").mkdir(parents=True)
    monkeypatch.setenv("VANGOGH_PLUGIN_ROOT", str(plugin))
    (home / "cache" / "fin.json").write_text(json.dumps({"role": "fin", "name": "财务"}), encoding="utf-8")
    out = _context(mod, capsys)
    assert f"{plugin}/skills/vangogh-role-fin/references/metrics.md" in out


# ---- usage ---------------------------------------------------------------------

def _usage(mod, capsys, monkeypatch, response) -> str:
    monkeypatch.setattr(mod.sync_pref, "_call", lambda tool, body, timeout=10.0: response)
    assert mod.main(["pref_tune", "usage"]) == 0
    return capsys.readouterr().out


def test_usage_degrades_on_tool_not_found(tune, capsys, monkeypatch) -> None:
    mod, _home = tune
    out = _usage(mod, capsys, monkeypatch, (404, {"error": {"code": "TOOL_NOT_FOUND"}}))
    assert "服务端还不支持使用摘要" in out and "继续用其它素材" in out


def test_usage_degrades_on_network_down_and_auth(tune, capsys, monkeypatch) -> None:
    mod, _home = tune
    assert "连不上网关" in _usage(mod, capsys, monkeypatch, (0, {"error": {"code": "NETWORK_ERROR"}}))
    assert "token 无效" in _usage(mod, capsys, monkeypatch, (401, {"error": {"code": "TOKEN_INVALID"}}))
    assert "HTTP 500" in _usage(mod, capsys, monkeypatch, (500, {"error": {"code": "INTERNAL"}}))


def test_usage_renders_digest_and_masks(tune, capsys, monkeypatch) -> None:
    mod, _home = tune
    digest = {
        "days": 30, "total_calls": 12, "scan_limit": 2000, "capped": True, "distinct_sql": 2,
        "by_role": [{"role_code": "ecom-ops-analyst", "calls": 12}],
        "by_table": [{"table": "orders", "calls": 9}],
        "by_template": [{"template_code": "tpl_a", "calls": 3,
                         "top_params": {"term": [{"value": "202611", "calls": 3}]}}],
        "sql_samples": [{"sql": "select * from orders where phone = '13812345678'", "count": 5,
                         "role_code": "ecom-ops-analyst", "last_ts": "2026-12-01T10:00:00"}],
    }
    out = _usage(mod, capsys, monkeypatch, (200, digest))
    assert "最近 30 天成功取数 12 次（记录较多，只统计了最近 2000 次）" in out
    assert "- orders：9 次" in out
    assert "tpl_a：3 次；常用参数 term=202611×3" in out
    assert "×5｜ecom-ops-analyst｜2026-12-01" in out
    assert "13812345678" not in out and "phone = '***'" in out


def test_usage_with_no_calls(tune, capsys, monkeypatch) -> None:
    mod, _home = tune
    out = _usage(mod, capsys, monkeypatch, (200, {"days": 30, "total_calls": 0}))
    assert "没有取数记录" in out


# ---- transcripts ---------------------------------------------------------------

def _user(text, **extra) -> dict:
    return {"type": "user", "message": {"role": "user", "content": text},
            "origin": {"kind": "human"}, "promptSource": "typed", **extra}


def _assistant_tool(name: str = TOOL) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": name, "input": {"sql": "select 1"}}]}}


def _session(tmp_path: Path, name: str, lines: list[dict], *, project: str = "-proj", age_days: float = 0) -> Path:
    path = tmp_path / "claude" / "projects" / project / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(ln, ensure_ascii=False) for ln in lines) + "\n", encoding="utf-8")
    if age_days:
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))
    return path


def test_transcripts_keeps_only_human_typed(tune, tmp_path) -> None:
    mod, _home = tune
    _session(tmp_path, "s1", [
        _user("以后复购率都按周看"),
        _assistant_tool(),
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "以后 结果"}]}, "toolUseResult": {"x": 1}},
        _user("元信息", isMeta=True),
        _user("压缩摘要", isCompactSummary=True),
        _user("子代理的话", isSidechain=True),
        _user("<task-notification>后台任务完成</task-notification>", origin={"kind": "task-notification"}),
        _user("采纳的建议", promptSource="suggestion_accepted"),
        _user("<local-command-stdout>ok</local-command-stdout>"),
        _user("<command-name>/clear</command-name>\n<command-message>clear</command-message>"),
        _user("<system-reminder>别管我</system-reminder>\n别主动给结论"),
        _user([{"type": "text", "text": "看这张图，按渠道拆"}, {"type": "image", "source": {}}]),
        {"type": "user", "message": {"role": "user", "content": "旧版本没有 origin 字段"}},
        "not a dict",
    ])
    items, stats = mod.collect_transcripts(30)
    texts = [t for _day, t in items]
    assert texts == ["以后复购率都按周看", "别主动给结论", "看这张图，按渠道拆", "旧版本没有 origin 字段"]
    assert stats["sessions"] == 1


def test_transcripts_skips_subagent_dir_and_sessions_without_vangogh_calls(tune, tmp_path) -> None:
    mod, _home = tune
    _session(tmp_path, "used", [_user("按 source_id 看渠道"), _assistant_tool("mcp__vangogh__run_template_sql")])
    _session(tmp_path, "other", [_user("帮我重构这个函数"), _assistant_tool("mcp__github__run_query")])
    _session(tmp_path, "mention", [_user("vangogh__ 这个前缀是什么意思")])
    _session(tmp_path, "old", [_user("很久以前说的"), _assistant_tool()], age_days=45)
    sub = tmp_path / "claude" / "projects" / "-proj" / "used" / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-1.jsonl").write_text(
        json.dumps(_user("子代理提示词")) + "\n" + json.dumps(_assistant_tool()) + "\n", encoding="utf-8")
    items, stats = mod.collect_transcripts(30)
    assert [t for _d, t in items] == ["按 source_id 看渠道"]
    assert stats == {"files": 3, "sessions": 1, "skipped": 0}


def test_transcripts_extracts_vangogh_command_args(tune, tmp_path) -> None:
    mod, _home = tune
    wrap = "<command-message>{0}</command-message>\n<command-name>/{0}</command-name>\n<command-args>{1}</command-args>"
    _session(tmp_path, "s1", [
        _user(wrap.format("vangogh:ask", "上周 9.9 渠道复购率")),
        _user(wrap.format("vangogh:doctor", "")),
        _user(wrap.format("clarify-first", "别的技能的参数")),
        # token-set 的参数就是 token：绝不能当成「说过的话」读出来
        _user(wrap.format("vangogh:token-set", "vangogh_secret_token_value")),
        _user(wrap.format("vangogh:prefs-tune", "off")),
        # 「!」bash 模式的命令与输出
        _user("<bash-input>cat .env</bash-input>"),
        _user("<bash-stdout>KEY=abc</bash-stdout><bash-stderr></bash-stderr>"),
        _assistant_tool(),
    ])
    items, _stats = mod.collect_transcripts(30)
    assert [t for _d, t in items] == ["上周 9.9 渠道复购率"]


def test_transcripts_respects_file_and_char_budget_and_masks(tune, tmp_path, monkeypatch) -> None:
    mod, _home = tune
    monkeypatch.setattr(mod, "TRANSCRIPT_ITEM_CHARS", 20)
    monkeypatch.setattr(mod, "TRANSCRIPT_TOTAL_CHARS", 35)
    monkeypatch.setattr(mod, "TRANSCRIPT_MAX_FILES", 2)
    _session(tmp_path, "new", [_user("查 13812345678 的订单"), _user("查 13812345678 的订单"),
                               _user("很长" * 50), _user("第三句话不该出现因为超预算"), _assistant_tool()])
    _session(tmp_path, "mid", [_user("第二个会话"), _assistant_tool()], age_days=1)
    _session(tmp_path, "old", [_user("第三个文件超出上限"), _assistant_tool()], age_days=2)
    items, stats = mod.collect_transcripts(30)
    texts = [t for _d, t in items]
    assert texts[0] == "查 *** 的订单"            # 脱敏 + 去重
    assert len(texts[1]) == 20 and texts[1].endswith("…")
    assert "第三句话不该出现因为超预算" not in texts
    assert stats["files"] == 2 and stats["skipped"] == 1
    assert "第三个文件超出上限" not in texts


def test_transcripts_command_survives_missing_dir(tune, capsys) -> None:
    mod, _home = tune
    assert mod.main(["pref_tune", "transcripts"]) == 0
    assert "没有找到可用的内容" in capsys.readouterr().out


# ---- reminder ------------------------------------------------------------------

def test_reminder_for_empty_prefs_throttled_and_capped(tune) -> None:
    mod, home = tune
    _prefs(home, TEMPLATE)
    first = mod.reminder_text(home, consume=True, now=NOW)
    assert "还没有设置个人偏好" in first and "/vangogh:prefs-tune off" in first
    assert mod.reminder_text(home, consume=True, now=NOW + timedelta(days=6)) == ""
    assert mod.reminder_text(home, consume=True, now=NOW + timedelta(days=8))
    assert mod.reminder_text(home, consume=True, now=NOW + timedelta(days=16))
    # 提醒过 3 次仍为空：不再提
    assert _state(home)["empty_remind_count"] == 3
    assert mod.reminder_text(home, consume=True, now=NOW + timedelta(days=60)) == ""


def test_reminder_not_consumed_without_flag(tune) -> None:
    mod, home = tune
    _prefs(home, TEMPLATE)
    assert mod.reminder_text(home, now=NOW)
    assert not (home / "preferences.tune.json").exists()
    assert mod.reminder_text(home, now=NOW)


def test_reminder_near_limit_and_appended_blocks(tune) -> None:
    mod, home = tune
    _prefs(home, "## 默认口径\n- 复购率不剔退款\n")
    assert mod.reminder_text(home, now=NOW) == ""
    _prefs(home, "## 默认口径\n" + "- 一条很长的偏好说明\n" * 80)
    assert "接近 1000 字上限" in mod.reminder_text(home, now=NOW)
    _prefs(home, "## 默认口径\n- 短\n" + "".join(_block(i) for i in range(1, 5)))
    assert mod.reminder_text(home, now=NOW) == ""
    _prefs(home, "## 默认口径\n- 短\n" + "".join(_block(i) for i in range(1, 6)))
    assert "5 条自动记录" in mod.reminder_text(home, now=NOW)


def test_mark_tuned_suppresses_reminder_and_turns_undecided_on(tune, capsys) -> None:
    mod, home = tune
    _prefs(home, "## 默认口径\n- 短\n" + "".join(_block(i) for i in range(1, 6)))
    assert mod.main(["pref_tune", "mark-tuned"]) == 0
    state = _state(home)
    assert state["enabled"] is True and state["last_tuned_at"]
    assert mod.reminder_text(home) == ""
    later = datetime.fromisoformat(state["last_tuned_at"]) + timedelta(days=8)
    assert mod.reminder_text(home, now=later)


def test_switch_three_states_and_disabled_never_reminds(tune, capsys) -> None:
    mod, home = tune
    _prefs(home, TEMPLATE)
    assert _switch(mod, home) == "未决定"
    assert mod.main(["pref_tune", "disable"]) == 0
    assert "关闭" in capsys.readouterr().out
    assert _switch(mod, home) == "关闭"
    assert mod.reminder_text(home, consume=True, now=NOW) == ""
    assert mod.main(["pref_tune", "reminder", "--consume"]) == 0
    assert capsys.readouterr().out == ""
    assert mod.main(["pref_tune", "enable"]) == 0
    assert _switch(mod, home) == "开启"
    assert mod.reminder_text(home, now=NOW)
    # 开关不动偏好文件
    assert (home / "preferences.md").read_text(encoding="utf-8") == TEMPLATE


# ---- 总开关的另外两处：append_pref 与 data-collector 本机命令段 -------------------

def _append(home: Path, body: str = "默认按周看") -> subprocess.CompletedProcess:
    env = {**os.environ, "VANGOGH_HOME": str(home), "HOME": str(home.parent),
           "VANGOGH_GATEWAY_URL": "http://127.0.0.1:9"}
    return subprocess.run(
        [sys.executable, str(PLUGIN / "scripts" / "append_pref.py"), "时间粒度"],
        input=body, capture_output=True, text=True, env=env, timeout=30, check=False,
    )


@pytest.mark.skipif(os.name == "nt", reason="fcntl")
def test_append_pref_refuses_when_disabled(tune) -> None:
    mod, home = tune
    _prefs(home, "- 原有\n")
    (home / "preferences.tune.json").write_text(json.dumps({"enabled": False}), encoding="utf-8")
    result = _append(home)
    assert result.returncode == 4 and "个人偏好已关闭" in result.stderr and "未记录" in result.stderr
    assert (home / "preferences.md").read_text(encoding="utf-8") == "- 原有\n"

    (home / "preferences.tune.json").write_text(json.dumps({"enabled": True}), encoding="utf-8")
    result = _append(home)
    assert result.returncode == 0, result.stderr
    assert "## 时间粒度\n默认按周看" in (home / "preferences.md").read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="fcntl")
def test_append_pref_seeds_new_file_without_template_examples(tune) -> None:
    _mod, home = tune
    result = _append(home)
    assert result.returncode == 0, result.stderr
    text = (home / "preferences.md").read_text(encoding="utf-8")
    assert "例：" not in text and text.startswith("# ")
    assert "## 时间粒度\n默认按周看" in text


def test_collector_overlay_drops_preferences_when_disabled(tune, monkeypatch) -> None:
    _mod, home = tune
    spec = importlib.util.spec_from_file_location("dc_overlay_under_test", PLUGIN / "scripts" / "dc_overlay.py")
    overlay = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(overlay)
    on = overlay.overlay(Path("/plugin"))
    assert "记本地偏好" in on and "append_pref.py" in on and "已关闭个人偏好" not in on
    (home / "preferences.tune.json").write_text(json.dumps({"enabled": False}), encoding="utf-8")
    off = overlay.overlay(Path("/plugin"))
    assert "用户已关闭个人偏好" in off and "一律丢弃" in off
    assert "记本地偏好：" not in off
    # 反馈类命令不受影响
    assert "collect_stage.py" in off
