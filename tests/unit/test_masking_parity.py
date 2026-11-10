"""守护：客户端 mask_diff.py 与 common/masking.py 的规则必须一致。

任一侧改动规则但未同步，CI 立刻红。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from vangogh.common.masking import DEFAULT_RULES as SERVER_RULES

REPO_ROOT = Path(__file__).resolve().parents[2]
CLIENT_SCRIPTS = [
    REPO_ROOT / "plugins" / "claude-code" / "vangogh" / "scripts" / "mask_diff.py",
    REPO_ROOT / "plugins" / "codex" / "vangogh" / "scripts" / "mask_diff.py",
]


def _extract_client_rules(client_script: Path) -> list[tuple[str, str, str]]:
    """从客户端脚本 AST 抽出 DEFAULT_RULES，避免 import 引入 stdin 副作用。"""
    source = client_script.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        # 兼容 `DEFAULT_RULES = [...]` 与 `DEFAULT_RULES: list[...] = [...]`
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "DEFAULT_RULES" in targets and node.value is not None:
                return ast.literal_eval(node.value)
        elif isinstance(node, ast.AnnAssign):
            if (
                isinstance(node.target, ast.Name)
                and node.target.id == "DEFAULT_RULES"
                and node.value is not None
            ):
                return ast.literal_eval(node.value)
    raise AssertionError(f"{client_script} 找不到 DEFAULT_RULES")


def test_client_server_masking_rules_identical():
    for client_script in CLIENT_SCRIPTS:
        client_rules = _extract_client_rules(client_script)
        assert client_rules == list(SERVER_RULES), (
            f"{client_script} 与服务端 common/masking.py 的 DEFAULT_RULES 不一致；"
            "请同步两侧后再提交"
        )


def test_client_rules_actually_compile_and_match():
    """规则单独可用（保险，防止有人改了正则却没测）。"""
    samples = {
        "phone": "13800001234",
        "email": "a@b.com",
        "order": "ORD123456",
        "idcard": "110101199001011234",
        "amount": "12345 元",
    }
    for client_script in CLIENT_SCRIPTS:
        rules = _extract_client_rules(client_script)
        for name, pat, _rep in rules:
            sample = samples.get(name)
            if sample is None:
                continue
            assert re.search(pat, sample), f"{client_script} 规则 {name!r} 无法匹配示例 {sample!r}"
