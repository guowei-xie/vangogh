"""Guard against Python syntax regressions inside the SessionStart hook heredoc.

`plugins/claude-code/vangogh/hooks/session-start.sh` embeds a Python script via
`"$PYBIN" - <<'PY' ... PY`. The heredoc body is quoted so shell expansion is
disabled, but the Python source still needs to parse cleanly — past bugs have
slipped through where a double-quoted Python string contained an unescaped `"`,
breaking the parse only at runtime (hook exits 1, Claude Code surfaces it as a
"non-blocking status code" startup error).

This test extracts the heredoc body and feeds it to compile() to catch such
mistakes at CI time.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK_PATH = (
    REPO_ROOT
    / "plugins"
    / "claude-code"
    / "vangogh"
    / "hooks"
    / "session-start.sh"
)


def _extract_python_heredoc(text: str) -> str:
    start_marker = "<<'PY'"
    end_marker = "\nPY\n"
    start = text.find(start_marker)
    assert start != -1, "session-start.sh 未找到 <<'PY' heredoc 起始标记"
    body_start = text.find("\n", start) + 1
    end = text.find(end_marker, body_start)
    assert end != -1, "session-start.sh 未找到对应的 PY 结束标记"
    return text[body_start:end]


def test_session_start_python_heredoc_parses():
    source = _extract_python_heredoc(HOOK_PATH.read_text(encoding="utf-8"))
    try:
        compile(source, str(HOOK_PATH) + ":<<PY>>", "exec")
    except SyntaxError as exc:
        pytest.fail(
            f"session-start.sh 内嵌 Python 语法错误："
            f"{exc.msg} @ line {exc.lineno} col {exc.offset}\n"
            f"  → {exc.text.rstrip() if exc.text else ''}"
        )
