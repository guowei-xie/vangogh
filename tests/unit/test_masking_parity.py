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


def test_idcard_fully_masked_not_half_by_phone_rule():
    """以前手机号规则先跑，身份证被遮掉中间 11 位、剩下一截明文。"""
    from vangogh.common.masking import Masker

    m = Masker()
    assert m.mask_text("身份证 110101199001011234 已核验") == "身份证 *** 已核验"
    assert m.mask_text("证件号11010119900101123X") == "证件号***"


def test_long_digit_runs_and_order_numbers_not_treated_as_phone():
    from vangogh.common.masking import Masker

    m = Masker()
    # 订单号整体按订单规则遮，不会被手机号规则切成半截
    assert m.mask_text("订单 ORD13800001234") == "订单 ***"
    # 更长的纯数字串（如 20 位流水号）里的 11 位片段不是手机号
    assert m.mask_text("流水 12345678901234567890") == "流水 12345678901234567890"


def test_plain_phone_still_masked():
    from vangogh.common.masking import Masker

    m = Masker()
    assert m.mask_text("联系 13800001234。") == "联系 ***。"
    assert m.mask_text("tel:13800001234,") == "tel:***,"


def test_phone_with_country_code_masked():
    from vangogh.common.masking import Masker

    m = Masker()
    assert m.mask_text("联系 +8613800001234。") == "联系 ***。"
    assert m.mask_text("tel:8613800001234,") == "tel:***,"
    assert m.mask_text("+86 13800001234") == "***"
