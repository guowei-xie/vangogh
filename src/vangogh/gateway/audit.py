"""审计日志写入。PRD §8 audit_log。"""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.hashing import canonical_json, sha256_hex
from vangogh.common.models import AuditLog


def payload_hash(payload: str) -> str:
    # 审计记录 SQL 摘要而非原文，防止审计表本身成为 SQL 泄露渠道
    return sha256_hex(payload)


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
    payload 只存哈希，原始 SQL 不落审计表。
    ``commit=False`` 时只 add 不 commit，调用方需自行管理事务（用于把审计写入与
    业务写入合到同一事务，例如 submit_feedback）。
    """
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
