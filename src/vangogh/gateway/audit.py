"""审计日志写入。 audit_log。"""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.config import get_config
from vangogh.common.hashing import canonical_json, sha256_hex
from vangogh.common.models import AuditLog
from vangogh.gateway.request_meta import current_request_meta

#: details.sql 的单条上限。原文用于运营下钻「用户查了什么」，超长的多半是
#: 大 IN 列表，前 4KB 足以看出意图。
AUDIT_SQL_MAX_CHARS = 4096


def payload_hash(payload: str) -> str:
    # payload_hash 用于同一条 SQL 的去重与对账；原文默认不落库（见 with_sql）
    return sha256_hex(payload)


def with_sql(details: dict[str, Any] | None, sql: str | None) -> dict[str, Any] | None:
    """把 SQL 原文（截断到 AUDIT_SQL_MAX_CHARS）合并进审计 details。

    仅在 ``[audit] log_sql = true`` 时生效，默认关闭（只存 payload_hash 摘要）。
    打开后运营能从用量看板下钻到「这个人具体查了什么」；查看权限与审计中心一致
    （audit.read），不做字面值脱敏：过滤值本身就是理解调用意图的关键信息。
    """
    if not sql or not get_config().audit.log_sql:
        return details
    out = dict(details or {})
    if len(sql) > AUDIT_SQL_MAX_CHARS:
        out["sql"] = sql[:AUDIT_SQL_MAX_CHARS]
        out["sql_truncated"] = True
    else:
        out["sql"] = sql
    return out


def truncate_params(params: dict[str, Any] | None, *, limit: int = 2000) -> Any:
    """模板取数的入参快照，用于审计。

    渲染层是注入面，出事时要能从审计日志复原一次调用的入参。截断是为了避免大数组
    把审计表撑爆，但保留可复原性——超限时存前缀预览并显式标记 ``_truncated``，
    而不是把整个字段丢掉。
    """
    if not params:
        return {}
    dumped = canonical_json(params)
    if len(dumped) <= limit:
        return params
    return {"_truncated": True, "_preview": dumped[:limit]}


async def write_audit(
    session: AsyncSession,
    *,
    token_hash: str | None,
    role_pack_id: int | None,
    tool: str,
    role_code: str | None = None,
    payload: str | None,
    tables: list[str] | None,
    ok: bool,
    err_code: str | None,
    latency_ms: int | None,
    rows_returned: int | None = None,
    details: dict[str, Any] | None = None,
    data_app_id: int | None = None,
    commit: bool = True,
) -> None:
    """写入一条审计记录。

    成功与失败均调用此函数，失败时 tables 可为 None（ACL 拦截前未解析出表名）。
    payload 列只存哈希；取数类调用的 SQL 原文由调用方经 with_sql 按配置放进 details。
    ``commit=False`` 时只 add 不 commit，调用方需自行管理事务（用于把审计写入与
    业务写入合到同一事务，例如 submit_feedback）。

    本次请求的来源信息（通道、客户端标识、协议版本，见 request_meta）自动并入 details；
    调用方显式给的同名键优先。
    """
    meta = current_request_meta()
    if meta:
        details = {**meta, **(details or {})}
    row = AuditLog(
        token_hash=token_hash,
        role_pack_id=role_pack_id,
        role_code=role_code,
        tool=tool,
        payload_hash=payload_hash(payload) if payload else None,
        tables=tables,
        ok=1 if ok else 0,
        err_code=err_code,
        latency_ms=latency_ms,
        rows_returned=rows_returned,
        details=details,
        data_app_id=data_app_id,
    )
    session.add(row)
    if commit:
        await session.commit()
