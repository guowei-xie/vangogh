"""业务库 schema 反射（只读 introspect）和 ad-hoc 只读 SQL 探查。

供 ``GET /_introspect/duckdb/tables/{name}`` 和 ChangeProposal 创建流程使用；
``run_business_query`` 给 admin ``POST /_introspect/duckdb/query`` 用，仅暴露给持有
``duckdb.query`` 权限的后台账号——是运营在批量起 metric / sql_template / table_doc
提案前做小样验证的合法通道。

路由路径与权限码里的 ``duckdb`` 是历史契约名（运营 skill、审计 tool 名都依赖它），
与当前引擎无关：SQL 用 ``[business_db] engine`` 所选引擎的方言。

写入 ``tables_meta`` 的路径共三条：``change_proposal_svc._write_table_doc``
（target_kind=table_doc 提案 apply）、``PATCH /tables/{name}``，以及远程数据源
的表结构同步 ``remote_source_svc.sync_tables``。
"""
from __future__ import annotations

import time
from typing import Any

from vangogh.common import business_store
from vangogh.common.config import get_config
from vangogh.common.errors import TableNotFound
from vangogh.common.sql_guard import reject_multi_statement
from vangogh.gateway.query_service import LOCAL_SOURCE


async def list_business_tables() -> list[dict[str, str]]:
    """枚举业务库内全部基表。

    供 ``GET /_introspect/duckdb/tables`` 使用。只读，不写 ``tables_meta``、
    不依赖 ``table_acl``——这是 admin 唯一允许的"全库表名探查"入口，下游用法是
    运营 / agent 在批量起 table_doc 提案前先确认哪些表值得入册。

    返回 ``[{name, schema}]``，按表名升序；业务库不可达 → 503 BUSINESS_DB_UNAVAILABLE。
    范围由引擎限定：MySQL 只看 ``database`` 这一个库，DuckDB 只看 ``allowed_schemas``。
    """
    return await business_store.list_tables()


async def run_business_query(sql: str, limit: int | None = None) -> dict[str, Any]:
    """admin 受控只读 SQL 探查。

    安全保障（本通道不过 sql_guard，不做 SQL 文本黑名单，避免拦截合法 CTE 等结构）：
    - 引擎层只读（DuckDB 只读挂载；MySQL 只读账号 + 只读会话）：写入 / DDL 被引擎拒绝；
    - ``query_timeout_ms``：到点中断查询；
    - 只允许单条语句；连接用完即关不回池（会话级 SET 不会污染网关查询）；
    - ``row_limit`` 行数上限：流式取 ``limit + 1`` 行判断截断，
      结果带 ``truncated``，不改写用户 SQL。

    错误一律翻译为 VangoghError（超时 / 连接不可用 / BACKEND_*），由 admin 错误中间件输出。
    """
    cfg = get_config().business_limits
    row_cap = max(1, cfg.row_limit)
    effective_limit = row_cap if limit is None or limit <= 0 else min(limit, row_cap)

    # 两种驱动都会执行多语句（aiomysql 强制带 CLIENT_MULTI_STATEMENTS），这里先拒
    reject_multi_statement(sql, business_store.dialect())
    started = time.monotonic()
    cols, rows, truncated = await business_store.run_select(
        sql, max_rows=effective_limit, discard_conn=True
    )
    return {
        "columns": cols,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
        "limit": effective_limit,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


async def introspect_business_table(name: str) -> dict[str, Any]:
    """只读探查业务库一张表的 schema。

    不写 tables_meta、不依赖 table_acl；返回 ``columns_json`` 兼容形态，
    让 agent 在创建 ``target_kind=table_doc`` 提案前直接拼 payload。
    列注释预填进 ``cn_name``。
    """
    cols = (await business_store.reflect_columns([name])).get(name) or []
    if not cols:
        raise TableNotFound(name, where="业务库中")
    schema = next(
        (t["schema"] for t in await business_store.list_tables() if t["name"] == name), ""
    )
    return {
        "name": name,
        "schema": schema,
        "columns": cols,
        "source": LOCAL_SOURCE,
    }
