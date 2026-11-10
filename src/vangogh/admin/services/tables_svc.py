"""业务库 schema 反射（只读 introspect）和 ad-hoc 只读 SQL 探查。

供 ``GET /_introspect/duckdb/tables/{name}`` 和 ChangeProposal 创建流程使用；
``run_business_query`` 给 admin ``POST /_introspect/duckdb/query`` 用，仅暴露给持有
``duckdb.query`` 权限的后台账号——是运营在批量起 metric / sql_template / table_doc
提案前做小样验证的合法通道。
写入 ``tables_meta`` 的路径共三条：``change_proposal_svc._write_table_doc``
（target_kind=table_doc 提案 apply）、``PATCH /tables/{name}``，以及远程数据源
的表结构同步 ``remote_source_svc.sync_tables``。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import duckdb

from vangogh.common.business_duckdb import QueryCancel, business_cursor, run_with_timeout
from vangogh.common.config import get_config
from vangogh.common.errors import (
    BusinessDbUnavailable,
    VangoghError,
    QueryTimeout,
    TableNotFound,
)


def _reflect_duckdb_schema(
    tables: list[str],
    allowed_schemas: list[str],
    known_schemas: dict[str, str],
) -> tuple[dict[str, str], dict[str, list[dict[str, Any]]]]:
    """在线程池内同步读 DuckDB information_schema。

    返回 ``(table_to_schema, cols_by_table)``：
    - 已知归属的表沿用 ``known_schemas``；
    - 未知归属的表用一次 IN 查询定位；
    - 然后再用一次 IN 查询拉所有列定义。
    """
    with business_cursor() as conn:
        table_to_schema: dict[str, str] = dict(known_schemas)
        unknown = [t for t in tables if t not in table_to_schema]
        if unknown and allowed_schemas:
            placeholders_schema = ",".join(["?"] * len(allowed_schemas))
            placeholders_table = ",".join(["?"] * len(unknown))
            rows = conn.execute(
                "SELECT table_schema, table_name "
                "FROM information_schema.tables "
                f"WHERE table_schema IN ({placeholders_schema}) "
                f"AND table_name IN ({placeholders_table})",
                [*allowed_schemas, *unknown],
            ).fetchall()
            for schema_name, table_name in rows:
                table_to_schema.setdefault(table_name, schema_name)

        located = [t for t in tables if t in table_to_schema]
        if not located:
            return table_to_schema, {}

        schemas_in_play = sorted({table_to_schema[t] for t in located})
        placeholders_schema = ",".join(["?"] * len(schemas_in_play))
        placeholders_table = ",".join(["?"] * len(located))
        rows = conn.execute(
            "SELECT table_schema, table_name, column_name, data_type, "
            "is_nullable, ordinal_position "
            "FROM information_schema.columns "
            f"WHERE table_schema IN ({placeholders_schema}) "
            f"AND table_name IN ({placeholders_table}) "
            "ORDER BY table_schema, table_name, ordinal_position",
            [*schemas_in_play, *located],
        ).fetchall()

        cols_by_table: dict[str, list[dict[str, Any]]] = {}
        for db, tbl, cname, ctype, nullable, _pos in rows:
            if table_to_schema.get(tbl) != db:
                continue
            # DuckDB 的 information_schema.columns 不暴露 column comment；
            # 中文名留空交给后台手工补，避免误覆盖。
            cols_by_table.setdefault(tbl, []).append(
                {
                    "name": cname,
                    "type": ctype,
                    "cn_name": "",
                    "semantic": "",
                    "masked": False,
                    "nullable": str(nullable).upper() == "YES",
                }
            )
        return table_to_schema, cols_by_table


def list_business_tables() -> list[dict[str, str]]:
    """枚举业务库内所有落在 ``allowed_schemas`` 范围内的表。

    供 ``GET /_introspect/duckdb/tables`` 使用。只读，不写 ``tables_meta``、
    不依赖 ``table_acl``——这是 admin 唯一允许的"全库表名探查"入口，下游用法是
    运营 / agent 在批量起 table_doc 提案前先确认哪些表值得入册。

    返回 ``[{name, schema}]``，按 ``(schema, name)`` 升序；业务库不可达 → 503
    BUSINESS_DB_UNAVAILABLE。``allowed_schemas`` 为空时返回 ``[]``——这是显式约束，
    不退化到列全库，避免跨 schema 信息泄漏。
    """
    cfg = get_config().business_duckdb
    allowed = list(cfg.allowed_schemas or [])
    if not allowed:
        return []
    with business_cursor() as conn:
        placeholders = ",".join(["?"] * len(allowed))
        rows = conn.execute(
            "SELECT table_schema, table_name "
            "FROM information_schema.tables "
            f"WHERE table_schema IN ({placeholders}) "
            "AND table_type = 'BASE TABLE' "
            "ORDER BY table_schema, table_name",
            allowed,
        ).fetchall()
    return [{"name": tbl, "schema": db} for db, tbl in rows]


def _run_query_with_limit(
    sql: str, limit: int, cancel: QueryCancel | None = None
) -> tuple[list[str], list[list[Any]], bool]:
    """同步跑一条 SELECT，按 ``limit`` 截断。

    用 ``fetchmany(limit + 1)`` 判断是否被截断——比包外层 LIMIT 安全（不改写用户 SQL，
    避免在 CTE / 子查询里破坏语义），也比 fetchall 后切片省内存。
    """
    with business_cursor(cancel) as conn:
        cur = conn.execute(sql)
        cols = [d[0] for d in (cur.description or [])]
        rows = cur.fetchmany(limit + 1)
        truncated = len(rows) > limit
        if truncated:
            rows = rows[:limit]
        return cols, [list(r) for r in rows], truncated


async def run_business_query(
    sql: str, limit: int | None = None
) -> dict[str, Any]:
    """admin 受控只读 SQL 探查。

    安全保障：
    - 业务库以 ``ATTACH ... (READ_ONLY)`` 挂载为默认库，写入 / DDL 被引擎拒绝；
      不做 SQL 文本黑名单，避免拦截合法 CTE 等结构。
    - ``business_duckdb.query_timeout_ms`` 超时：放弃等待并 interrupt 查询。
    - ``business_duckdb.row_limit`` 行数上限（fetch 时截断，结果里带 ``truncated``）。
    - schema 隔离继承自 ``.duckdb`` 文件本身（与 introspect 现状一致）。

    异常映射沿用 gateway/business_db.py 的策略，但这里只做最小翻译：超时 →
    ``QueryTimeout``；连接失败 → ``BusinessDbUnavailable``；其它 DuckDB 错 → 由调用方
    （路由）统一交给 admin 错误中间件，避免本服务侵入 gateway 的私有 helper。
    """
    cfg = get_config().business_duckdb
    row_cap = max(1, cfg.row_limit)
    if limit is None or limit <= 0:
        effective_limit = row_cap
    else:
        effective_limit = min(limit, row_cap)
    timeout_s = cfg.query_timeout_ms / 1000

    started = time.monotonic()
    try:
        cols, rows, truncated = await run_with_timeout(
            _run_query_with_limit, sql, effective_limit, timeout_s=timeout_s
        )
    except asyncio.TimeoutError as e:
        raise QueryTimeout() from e
    except VangoghError:
        raise
    except duckdb.IOException as e:
        raise BusinessDbUnavailable(
            f"业务 DuckDB 不可用: {str(e).splitlines()[0][:120]}"
        ) from e
    # 其它 duckdb.Error（语法 / 绑定 / Catalog）原样冒泡——admin 错误中间件把它兜成
    # 500 InternalError 会丢失 engine_message；这里包成 BackendSqlError 给出更可用的提示。
    except duckdb.Error as e:
        # 延迟导入避免和 gateway 的循环依赖：BackendSqlError 在 common/errors。
        from vangogh.common.errors import BackendSqlError
        raise BackendSqlError(str(e)) from e

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return {
        "columns": cols,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
        "limit": effective_limit,
        "elapsed_ms": elapsed_ms,
    }


def introspect_business_table(name: str) -> dict[str, Any]:
    """只读探查业务库一张表的 schema。

    不写 tables_meta、不依赖 table_acl；返回 ``columns_json`` 兼容形态，
    让 agent 在创建 ``target_kind=table_doc`` 提案前直接拼 payload。
    schema 必须落在 ``allowed_schemas`` 内，否则视作"业务库中不存在该表"，
    防止跨 schema 信息泄漏。
    """
    cfg = get_config().business_duckdb
    allowed = list(cfg.allowed_schemas or [])
    table_to_schema, cols_by_table = _reflect_duckdb_schema(
        [name], allowed, known_schemas={}
    )
    cols = cols_by_table.get(name) or []
    if not cols:
        raise TableNotFound(name, where="业务库中")
    return {
        "name": name,
        "schema": table_to_schema.get(name),
        "columns": cols,
        "source": "duckdb",
    }


