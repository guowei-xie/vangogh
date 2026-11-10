"""DescribeTableReq 同时接受 `table` 与 `table_name` 的验证。

动机：角色包 ACL JSON 暴露的字段名是 ``table_name``（见 list_tables / get_role_pack
返回结构），但 MCP 工具历史上只收 ``table``。调用方按 ACL JSON 字段名直接构造请求
时会被 Pydantic 校验拒绝（BAD_REQUEST: table Field required）。本测试钉死两种字段
名都能通，避免回归。
"""
from __future__ import annotations

import pytest

from vangogh.gateway.mcp_handlers import DescribeTableReq


def test_describe_table_accepts_table_field():
    req = DescribeTableReq.model_validate(
        {"role_code": "r", "table": "foo"}
    )
    assert req.table == "foo"


def test_describe_table_accepts_table_name_alias():
    req = DescribeTableReq.model_validate(
        {"role_code": "r", "table_name": "foo"}
    )
    assert req.table == "foo"


def test_describe_table_missing_both_fields_raises():
    with pytest.raises(Exception):
        DescribeTableReq.model_validate({"role_code": "r"})
