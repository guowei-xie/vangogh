"""服务端下发的编号（角色编码、方法 id、工作流 id）要拼进本机文件名，统一在这里校验。

编号由运营在后台录入，网关不校验格式；直接拼路径的话，一个带 ``/`` 或 ``..`` 的编号就能把
文件写到别处。规则：字母数字或下划线开头，只含字母数字和 ``. _ -``，最长 128。

同一条规则还写在两处无法 import 本模块的地方，改这里要一起改：
- scripts/bootstrap.sh 的 ``valid_id``（shell）
- vangogh_run_method.py 的 ``_ID_RE``（它被拷进每个角色的 methods/ 目录单独运行）
"""
from __future__ import annotations

import re
import sys

ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\Z")


def valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(ID_RE.match(value))


def filter_valid(items: list[dict] | None, key: str = "id", label: str = "编号") -> list[dict]:
    """留下编号合规的条目；不合规的在 stderr 说一声后跳过（stdout 可能是注入通道，不能碰）。"""
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if valid_id(item.get(key)):
            out.append(item)
        else:
            sys.stderr.write(f"[vangogh] 跳过{label}不合规的条目：{item.get(key)!r}\n")
    return out
