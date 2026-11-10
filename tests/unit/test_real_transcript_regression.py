"""Golden-transcript regression — guards against the 2026-05-25 hook detection
blind spot.

历史教训：plugin 0.1.1 让 Claude Code 注册 MCP server 成功，但工具名实际带的
``mcp__plugin_<plugin-name>_<server-name>__`` 前缀与 detect/scorer 硬编码的
``mcp__vangogh__`` 不一致，data-collector Stop hook 全程静默退出。

本测试用真实生产 transcript 的脱敏片段做回归。claude-code 端的 data-collector
已 agent 化（无 detect/score 脚本），现仅覆盖仍走脚本检测的 codex 端。
fixture 见 tests/unit/fixtures/transcripts/。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "transcripts"
CLAUDE_CODE_FIXTURE = FIXTURE_DIR / "claude_code_plugin_mcp_sample.jsonl"

CODEX_SCRIPTS = REPO_ROOT / "plugins" / "codex" / "vangogh" / "scripts"
DETECT_SCRIPT = CODEX_SCRIPTS / "detect_data_tool_use.py"
SCORE_SCRIPT = CODEX_SCRIPTS / "score_collection_opportunity.py"


def _load(path: Path, alias: str):
    spec = importlib.util.spec_from_file_location(alias, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


def test_detect_recognizes_plugin_prefixed_mcp_tools(tmp_path: Path) -> None:
    """生产前缀 ``mcp__plugin_vangogh_vangogh__*`` 必须被识别为 has_call=1。"""
    detect_mod = _load(DETECT_SCRIPT, "detect_codex")
    # codex 接收 transcript + project_dir 两参数
    result = detect_mod.detect(str(CLAUDE_CODE_FIXTURE), str(tmp_path))
    assert result.has_call is True, (
        "真实 transcript 中含 mcp__plugin_vangogh_vangogh__* 调用，"
        "detect 必须返回 HAS_CALL=1。若失败，多半是 plugins/_shared/vangogh_mcp_naming.py 的正则又被改窄了。"
    )
    assert result.match_reason.startswith("transcript:mcp:"), result.match_reason
    # fixture 含 run_query 调用，必属取数子集
    assert result.has_query_call is True, "fixture 里的 run_query 必须被识别为取数类工具。"
    assert result.query_reason.startswith("transcript:mcp:"), result.query_reason
    # transcript 里含 1 个真实 user turn（脱敏后保留）+ 1 个仅含 tool_result 的 user 块（不计）
    assert result.user_turns == 1, result.user_turns


def test_score_returns_data_tool_signal(tmp_path: Path) -> None:
    """scorer 必须读到 data_tools 列表（即识别到 MCP 调用），不再退化为 no-data-tool。"""
    score_mod = _load(SCORE_SCRIPT, "score_codex")
    result = score_mod.score(str(CLAUDE_CODE_FIXTURE), str(tmp_path), mode="eager")
    # eager 模式下任何 data tool 调用都至少给一个候选
    assert result.candidate_hints >= 1, (
        "scorer 在 eager 模式下没识别出任何候选；通常意味着 _find_data_tool/_iter_strings 没匹配到生产前缀。"
    )
    assert result.reason != "no-data-tool", result.reason
