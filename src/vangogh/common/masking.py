"""脱敏正则。PRD §12.1。"""
from __future__ import annotations

import re
from typing import Iterable

DEFAULT_RULES: list[tuple[str, str, str]] = [
    # (name, pattern, replacement)
    ("phone", r"1\d{10}", "***"),
    ("email", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "***@***"),
    ("order", r"(?:ORD|TXN)\d{6,}", "***"),
    ("idcard", r"[1-9]\d{16}[0-9Xx]", "***"),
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
