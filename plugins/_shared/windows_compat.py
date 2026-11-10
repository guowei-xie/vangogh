"""windows_compat —— vangogh Python 侧 Windows 兼容工具。

mac/linux 一律 no-op，行为不变。Windows 下：
  - force_utf8_io(): 把 stdout/stderr/stdin 重新绑定为 UTF-8，避免 GBK 解码乱码
  - read_text_utf8_bom(path): 用 utf-8-sig 读文本，全平台启用（无 BOM 时与 utf-8 等价）

调用约定：所有需要承载中文 I/O 的 Python 入口（main / heredoc）应在最早期调用
``force_utf8_io()``；读 staging / cache 等用户可手写的文本文件统一走
``read_text_utf8_bom()``。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def force_utf8_io() -> None:
    """Windows 下重新绑定 stdout/stderr/stdin 为 UTF-8。mac/linux no-op。"""
    if sys.platform != "win32":
        return
    for stream_name in ("stdout", "stderr", "stdin"):
        stream = getattr(sys, stream_name, None)
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def read_text_utf8_bom(path: str | Path) -> str:
    """读取文本文件，自动剥离 UTF-8 BOM；全平台启用。"""
    return Path(path).read_text(encoding="utf-8-sig")


def dump_json_no_bom(obj: Any, path: str | Path, *, indent: int | None = None) -> None:
    """写 JSON 时统一 UTF-8 无 BOM、LF 行尾；全平台一致。"""
    p = Path(path)
    p.write_text(
        json.dumps(obj, ensure_ascii=False, indent=indent),
        encoding="utf-8",
        newline="\n",
    )
