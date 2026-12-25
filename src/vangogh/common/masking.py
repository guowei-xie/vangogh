"""脱敏正则。"""
from __future__ import annotations

import re
from typing import Iterable

DEFAULT_RULES: list[tuple[str, str, str]] = [
    # (name, pattern, replacement)
    # 身份证必须先于手机号：否则手机号规则先吃掉身份证中间的 11 位，只遮住一半。
    # 数字类规则前后都要求不是数字/字母，避免把更长数字串或订单号的一段当成手机号。
    ("idcard", r"(?<![0-9A-Za-z])[1-9]\d{16}[0-9Xx](?![0-9A-Za-z])", "***"),
    # 允许带 +86 / 86 国家码前缀：否则 8613812345678 里的 1 前面是数字，整段漏遮。
    ("phone", r"(?<![0-9A-Za-z])(?:\+?86[- ]?)?1\d{10}(?!\d)", "***"),
    ("email", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "***@***"),
    ("order", r"(?:ORD|TXN)\d{6,}", "***"),
    # 金额（≥1000）：必须有币种/金额上下文，避免误伤订单号、年份、ID 等纯数字
    ("amount", r"(?:[¥￥$]\s*|金额[：:= ]*)\d{4,}(?:\.\d+)?|\d{4,}(?:\.\d+)?\s*元", "<amt>"),
]


class Masker:
    def __init__(self, rules: Iterable[tuple[str, str, str]] = DEFAULT_RULES) -> None:
        self._compiled: list[tuple[str, re.Pattern[str], str]] = [
            (name, re.compile(pat), rep) for name, pat, rep in rules
        ]

    def mask_text(self, text: str) -> str:
        out = text
        for _, pat, rep in self._compiled:
            out = pat.sub(rep, out)
        return out

    def mask_value(self, v: object) -> object:
        if isinstance(v, str):
            return self.mask_text(v)
        return v

    def mask_row(self, row: list[object], sensitive_cols: set[int]) -> list[object]:
        """按列下标脱敏一行数据。

        sensitive_cols 非空时：标记列整体替换为 "***"，其余列仍跑文本正则；
        sensitive_cols 为空时：全列仅做文本正则，作为未登记敏感列的兜底防线。
        """
        if not sensitive_cols:
            # 仍跑文本级正则以兜底
            return [self.mask_value(v) for v in row]
        out: list[object] = []
        for i, v in enumerate(row):
            if i in sensitive_cols:
                out.append("***")
            else:
                out.append(self.mask_value(v))
        return out


_default_masker: Masker | None = None


def default_masker() -> Masker:
    global _default_masker
    if _default_masker is None:
        _default_masker = Masker()
    return _default_masker
