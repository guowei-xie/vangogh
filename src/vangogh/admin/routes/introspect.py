"""schema introspection、ad-hoc 业务库 SQL 探查与远程数据源探查/同步。

存在意义：
- 列表 / 单表 schema：agent 在创建 ``target_kind=table_doc`` 的 ChangeProposal 前，
  需要拿业务库的真实字段元数据来填 ``schema_name`` / ``columns_json``；这是 agent
  唯一允许的"探查不写库"入口。``tables_meta`` 的写入路径共三条：提案 apply、
  ``PATCH /tables/{name}``、以及本模块的 ``POST /sources/{code}/sync-tables``
  （远程数据源表结构同步，见下）。返回结构与 ``tables_meta.columns_json`` 对齐。
- ``POST /duckdb/query``：运营在批量起 metric / sql_template / table_doc 提案前
  对业务库跑一次性只读 SQL 验证；底层连接强制 ``read_only=True``，每次调用都落
  ``vangogh_audit_log``（``tool='admin.duckdb.query'``）。需独立的 ``duckdb.query``
  权限，不与 ``tables.read`` 复用——SQL 能读到行级数据，比看 schema 危险一档。
- ``/sources/*``：远程数据源（config.ini ``[data_source.*]``）的清单/健康检查/
  结构对比与元数据同步；config 是真源，这里没有 CRUD。
"""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.services import remote_source_svc, tables_svc
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError
from vangogh.gateway.audit import write_audit

router = APIRouter(prefix="/_introspect", tags=["introspect"])

_TABLES_READ = Depends(require_perm("tables.read"))
_DUCKDB_QUERY = Depends(require_perm("duckdb.query"))
_SOURCES_READ = Depends(require_perm("data_sources.read"))
_SOURCES_WRITE = Depends(require_perm("data_sources.write"))


@dataclass
class _AuditRec:
    """_audited_admin_call 的可写记录：body 内回填成功侧的审计字段。"""

    tables: list[str] | None = None
    rows_returned: int = 0
    details: dict[str, Any] = field(default_factory=dict)


@asynccontextmanager
async def _audited_admin_call(
    session: AsyncSession,
    *,
    tool: str,
    payload: str,
    actor: str,
    extra: dict[str, Any] | None = None,
):
    """admin 动作"成败两路都落审计"的统一包装（对照 external_api/_audit.py 的范式）。

    with 体内正常返回 → 写 ok=True（rows_returned/tables/details 取 rec 回填值）；
    抛 VangoghError → 写 ok=False + err_code 后原样上抛。details 恒带 actor。
    """
    rec = _AuditRec(details={"actor": actor, **(extra or {})})
    started = time.monotonic()
    # "ok" / VangoghError 错误码；None = 非业务异常——与既有行为一致不落审计，交 500 兜底
    outcome: str | None = None
    try:
        yield rec
        outcome = "ok"
    except VangoghError as e:
        outcome = e.code
        raise
    finally:
        if outcome is not None:  # 成败两路的唯一写点
            await write_audit(
                session,
                token_hash=None,
                role_pack_id=None,
                tool=tool,
                payload=payload,
                tables=rec.tables,
                ok=outcome == "ok",
                err_code=None if outcome == "ok" else outcome,
                latency_ms=int((time.monotonic() - started) * 1000),
                rows_returned=rec.rows_returned,
                details=rec.details,
            )


@router.get("/duckdb/tables")
async def list_duckdb_tables(
    _p: AdminPrincipal = _TABLES_READ,
):
    """枚举 ``business_duckdb.allowed_schemas`` 内的所有业务表。

    供 agent / 运营在批量起 ``target_kind=table_doc`` 提案前先确认表面——admin REST
    唯一允许的"全库表名"出口。只读，不读 ``tables_meta``、不写库。

    - 业务库不可达 → 503 BUSINESS_DB_UNAVAILABLE
    - 返回 ``[{name, schema}]``，按 ``(schema, name)`` 升序；``allowed_schemas`` 为空时返回 ``[]``
    """
    return await asyncio.to_thread(tables_svc.list_business_tables)


@router.get("/duckdb/tables/{name}")
async def introspect_duckdb_table(
    name: str,
    _p: AdminPrincipal = _TABLES_READ,
):
    """只读探查业务库一张表的 schema；不写 tables_meta。

    - 表不在 ``business_duckdb.allowed_schemas`` 限定的 schema 范围内 → 404
    - 业务库不可达 → 503 BUSINESS_DB_UNAVAILABLE
    - 返回 ``{name, schema, columns:[{name, type, nullable, cn_name, semantic, masked}], source:"duckdb"}``
    """
    return await asyncio.to_thread(tables_svc.introspect_business_table, name)


# ---------------- 远程数据源（config.ini [data_source.*]）----------------
# config 是数据源唯一真源，这里只有查看/健康检查/结构对比/同步，没有 CRUD。
# health 与 sync 都会触达远端服务，每次调用（无论成败）落 audit_log，
# tool 名走 admin.* 前缀（audit_source 分类约定）。


@router.get("/sources")
async def list_remote_sources(
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _SOURCES_READ,
):
    """config 内全部远程数据源段的投影 + 每源已同步表数。

    永不下发 api_key（只给 ``api_key_configured`` 布尔）——响应会进浏览器与日志。
    """
    return {"sources": await remote_source_svc.list_sources(session)}


@router.get("/sources/{code}/health")
async def remote_source_health(
    code: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _SOURCES_READ,
):
    """调远端 /me 做健康检查：应用信息、可查表、生效限流与查询限制。"""
    async with _audited_admin_call(
        session,
        tool="admin.data_source.health",
        payload=code,
        actor=principal.username,
        extra={"source_code": code},
    ):
        return await remote_source_svc.source_health(code)


@router.get("/sources/{code}/tables")
async def remote_source_tables_diff(
    code: str,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _SOURCES_READ,
):
    """远端可查表 vs 本地 TablesMeta 的结构对比（new/synced/drifted/conflict/not_ready）。

    drifted 直接回应远端动态列漂移（如远端新增类别产生的 c_N 列）：
    不重新同步的话，模板渲染的列白名单里没有新列。
    """
    return await remote_source_svc.diff_tables(session, code)


class SyncSourceTablesReq(BaseModel):
    """缺省（tables=None）同步远端全部可查表；指定列表则只同步这些表。"""

    tables: list[str] | None = Field(default=None)


@router.post("/sources/{code}/sync-tables")
async def sync_remote_source_tables(
    code: str,
    req: SyncSourceTablesReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _SOURCES_WRITE,
):
    """把远端表结构 upsert 进 tables_meta（source_code=code）。

    同名但来源不同的存量行跳过并报 conflict；远端底表尚未建成的表跳过并报
    not_ready（不拖垮其余表）；本地 sensitivity 与列级 masked
    标记不被覆盖。每次调用落审计（tool='admin.data_source.sync_tables'）。
    """
    async with _audited_admin_call(
        session,
        tool="admin.data_source.sync_tables",
        payload=code,
        actor=principal.username,
        extra={"source_code": code},
    ) as rec:
        rec.tables = req.tables
        result = await remote_source_svc.sync_tables(session, code, req.tables)
        rec.tables = [u["name"] for u in result["upserted"]]
        rec.rows_returned = len(result["upserted"])
        rec.details.update(
            upserted=len(result["upserted"]),
            conflicts=[c["name"] for c in result["conflicts"]],
            not_found=result["not_found"],
            not_ready=result["not_ready"],
        )
        return result


class DuckdbQueryReq(BaseModel):
    """admin 只读 SQL 探查入参。

    ``sql`` 上限 20k 字符——避免拍脑袋贴整段产品取数到审计表；如果运营真要跑长 SQL，
    应该走 ``sql_template`` 资产 + 客户端 gateway 而不是这里。``limit`` 可选，最终上限
    被 ``business_duckdb.row_limit`` 截顶。
    """

    sql: str = Field(..., min_length=1, max_length=20000)
    limit: int | None = Field(default=None, ge=1)


@router.post("/duckdb/query")
async def query_duckdb(
    req: DuckdbQueryReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _DUCKDB_QUERY,
):
    """对业务库跑只读 SQL；read_only 连接 + row_limit 截断 + 审计落库。

    设计取舍：
    - 不做 SQL 文本黑名单——靠 ``read_only=True`` 在引擎层挡掉写操作；任何 INSERT /
      UPDATE / DELETE / CREATE / ATTACH 会被 DuckDB 直接报 ``BACKEND_SQL_ERROR``。
    - 每次调用（无论成败）都写一条 ``vangogh_audit_log``，``payload_hash`` 是 SQL
      的 sha256（不存原文），``details.actor`` 记 admin 用户名，便于事后追责。
    - 大结果集 ``truncated=true`` 提示运营换更精确的 ``WHERE`` 而不是放任全表扫。
    """
    async with _audited_admin_call(
        session,
        tool="admin.duckdb.query",
        payload=req.sql,
        actor=principal.username,
    ) as rec:
        result = await tables_svc.run_business_query(req.sql, req.limit)
        rec.rows_returned = result["row_count"]
        rec.details.update(truncated=result["truncated"], elapsed_ms=result["elapsed_ms"])
        return result
