"""本地业务库的统一入口：按 ``[business_db] engine`` 分派到 DuckDB 或 MySQL。

gateway 与 admin 只依赖本模块，不直接引用具体引擎。两个引擎模块提供同一组协程：
``run_select`` / ``list_tables`` / ``reflect_columns`` / ``close_pools``，异常一律是可枚举的
VangoghError。新增引擎时实现这四个函数，并在 ``_module`` 里登记。

``dialect()`` 是本地业务库方言的唯一出处：sql_guard 必须用与执行端同一种方言解析和生成
SQL，否则字符串 / 注释的词法分歧可以绕过表 ACL。引擎名即 sqlglot 方言名。
"""
from __future__ import annotations

from types import ModuleType
from typing import Any

from vangogh.common import business_duckdb, business_mysql
from vangogh.common.config import get_config


def _module() -> ModuleType:
    return business_mysql if get_config().business_db.engine == "mysql" else business_duckdb


def dialect() -> str:
    """本地业务库的 SQL 方言（``duckdb`` / ``mysql``）。"""
    return get_config().business_db.engine


async def run_select(
    sql: str, *, max_rows: int | None = None, discard_conn: bool = False
) -> tuple[list[str], list[list[Any]], bool]:
    """执行一条只读 SQL，返回 ``(columns, rows, truncated)``；参数语义见各引擎实现。"""
    return await _module().run_select(sql, max_rows=max_rows, discard_conn=discard_conn)


async def list_tables() -> list[dict[str, str]]:
    """业务库内可见的全部基表，``[{name, schema}]``。"""
    return await _module().list_tables()


async def reflect_columns(tables: list[str]) -> dict[str, list[dict[str, Any]]]:
    """按表反射列定义（columns_json 兼容形态）；不存在的表不出现在结果里。"""
    return await _module().reflect_columns(tables)


async def close_pools() -> None:
    """进程退出时释放连接（gateway / admin 的 lifespan 调用）。"""
    await _module().close_pools()
