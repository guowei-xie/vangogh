#!/usr/bin/env python3
"""客户端脱敏脚本：stdin → stdout，data-collector agent 调用。

规则镜像 src/vangogh/common/masking.py:DEFAULT_RULES。
两侧规则**必须保持一致**；CI 由 tests/unit/test_masking_parity.py 守护。

用法：
    cat diff.txt | mask_diff.py
    echo "13800001234 / a@b.com / 订单号 ORD12345678" | mask_diff.py
"""
from __future__ import annotations

import re
import sys

# Windows 兼容层（UTF-8 I/O + BOM 容忍）
_HERE = __import__("pathlib").Path(__file__).resolve().parent
for _shared in (
    _HERE / "_shared",
    _HERE.parent.parent.parent.parent / "plugins" / "_shared",
):
    if (_shared / "windows_compat.py").is_file():
        __import__("sys").path.insert(0, str(_shared))
        break
try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

# (name, pattern, replacement)
# 与 src/vangogh/common/masking.py:DEFAULT_RULES 严格一致
DEFAULT_RULES: list[tuple[str, str, str]] = [
    ("phone", r"1\d{10}", "***"),
    ("email", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "***@***"),
    ("order", r"(?:ORD|TXN)\d{6,}", "***"),
    ("idcard", r"[1-9]\d{16}[0-9Xx]", "***"),
    ("amount", r"(?:[¥￥$]\s*|金额[：:= ]*)\d{4,}(?:\.\d+)?|\d{4,}(?:\.\d+)?\s*元", "<amt>"),
]

MASKED_TAG = "<!-- masked-by-data-collector -->"


def mask_text(text: str) -> str:
    out = text
    for _, pat, rep in DEFAULT_RULES:
        out = re.sub(pat, rep, out)
    return out


def main(argv: list[str]) -> int:
    force_utf8_io()
    raw = sys.stdin.read()
    if not raw:
        return 0
    masked = mask_text(raw)
    # 仅在确实命中过任一规则时追加标签，避免对纯净文本误标
    if masked != raw:
        sys.stdout.write(f"{MASKED_TAG}\n{masked}")
    else:
        sys.stdout.write(masked)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
