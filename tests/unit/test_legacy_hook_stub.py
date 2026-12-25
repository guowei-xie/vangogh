"""旧版钩子路径的兼容占位：文件在、能成功退出、新版 hooks.json 不登记它。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[2] / "plugins/claude-code/vangogh/hooks"


def test_pre_tool_use_stub_exits_zero() -> None:
    stub = HOOKS / "pre-tool-use.sh"
    assert stub.is_file(), "旧版会话自动更新后仍会调这个路径，删掉会每次报 hook failed"
    r = subprocess.run(["bash", str(stub)], input=b'{"tool_name":"Bash"}', capture_output=True, timeout=10)
    assert r.returncode == 0 and r.stdout == b""


def test_stub_not_registered() -> None:
    hooks = json.loads((HOOKS / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert "PreToolUse" not in hooks
    assert "pre-tool-use.sh" not in json.dumps(hooks)
