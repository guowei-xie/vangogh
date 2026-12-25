"""只读查询的共享执行管道：校验 → 执行 → 脱敏 → 审计。

MCP 工具（run_query / run_template_sql）、对外取数服务（/api/v1）与后台试跑
（admin data_apps dry-run）三条链路共用本模块，保证防护强度与审计口径一致。
调用方身份用 QueryActor 表达，与 TokenCtx / RolePack / DataApp 等具体实体解耦。
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common import business_store
from vangogh.common.config import REMOTE_DEFAULT_DIALECT, get_config
from vangogh.common.errors import (
    ColumnNotFound,
    CrossSourceJoin,
    ForbiddenColumn,
    ForbiddenTable,
    SqlParseFailed,
    TableArchived,
    TableNotFound,
    VangoghError,
)
from vangogh.common.masking import default_masker
from vangogh.common.models import SqlTemplate, TablesMeta
from vangogh.common.sql_guard import (
    RoleACL,
    count_rewrite,
    extract_table_names,
    validate_sql,
)
from vangogh.common.template_render import (
    RenderPolicy,
    analyze,
    detect_mode,
    identifier_whitelist_needed,
    render_sql,
)
from vangogh.gateway.audit import with_sql, write_audit
from vangogh.gateway.business_db import execute_select
from vangogh.gateway.remote_source import execute_remote_select

# tables_meta.source_code 的对外投影：NULL/未登记 = 本地业务库。
# "local" 是契约值（agent 看 list_tables().source、前端做字符串比较），
# 所有出口都必须经 source_label() 投影，不许各自手写 `or "local"`。
LOCAL_SOURCE = "local"


def source_label(source_code: str | None) -> str:
    return source_code or LOCAL_SOURCE


@dataclass(frozen=True)
class QueryActor:
    """一次查询的发起方身份，决定审计记录归属。

    - MCP 链路：token_hash + role_pack_id + role_code
    - 对外取数服务：token_hash=key_hash + data_app_id
    - 后台试跑：data_app_id（details.actor 由调用方通过 audit_details 补充）
    """

    token_hash: str | None = None
    role_pack_id: int | None = None
    data_app_id: int | None = None
    role_code: str | None = None


def _reclassify_denied_column(err: VangoghError, acl: RoleACL) -> VangoghError:
    """把重写层拦下的禁列从"列不存在"翻回"列不允许"。

    受限表重写把禁列从子查询的输出里剔掉，于是引擎报的是列不存在 →
    ``BACKEND_COLUMN_MISSING``。那个错误对调用方是**误导性**的：agent 会以为自己列名
    写错了，然后换着花样重试同一个被禁的字段，既浪费配额又永远试不出来。

    这里认出"它其实在本角色的禁列里"，改抛 ``FORBIDDEN_COLUMN``——与检查层（能判出列
    归属时直接抛的那个）口径一致，调用方拿到的始终是"这是权限问题，别再试了"。

    只对本地业务库路径有效：远程源的错误映射（``remote_source._translate_remote_error``）
    没有 BACKEND_COLUMN_MISSING 分支，被重写拦下的禁列会落到 DATA_SOURCE_UNAVAILABLE。
    这是"把权限语义寄存在引擎报错文本里"这一设计的固有代价，真正的解法是在执行前就静态
    判定（重写层已经知道自己裁了哪些列，见 _rewrite_restricted_tables 的 TODO）。
    """
    if err.code != "BACKEND_COLUMN_MISSING":
        return err
    column = (err.details or {}).get("column")
    if not column:
        return err
    for table in acl.allowed_tables:
        if column in acl.denied_columns(table):
            return ForbiddenColumn(table, column)
    return err


def _reclassify_unknown_column(
    err: VangoghError, meta_rows: dict[str, TablesMeta], tables: Iterable[str]
) -> VangoghError:
    """把「平台根本没登记过的列」从平台故障翻成列名写错。

    引擎报列不存在时一律映射成 ``BACKEND_COLUMN_MISSING``（fix_by=ops，提示「作为平台故障
    上报」）。那个结论只在列**登记过**时成立；模型拼错列名、凭语义造列名时，列根本不在元数据里，
    却被引导去报平台故障而不是改 SQL。这里按 SQL 涉及的表的登记字段判一次：

    - 列在其中任何一张表登记过 → 保持 BACKEND_COLUMN_MISSING（真的是结构漂移）；
    - 涉及的表都有字段登记、且都没有这个列 → COLUMN_NOT_FOUND（fix_by=model）；
    - 有表没登记字段清单 → 判不了，保持原样。

    和 ``_reclassify_denied_column`` 一样只对本地业务库路径有效（远程源没有这个错误码）。
    """
    if err.code != "BACKEND_COLUMN_MISSING":
        return err
    column = str((err.details or {}).get("column") or "")
    names = list(dict.fromkeys(tables))
    if not column or not names:
        return err
    for name in names:
        row = meta_rows.get(name)
        registered = {c.lower() for c in ordered_column_names(row)} if row is not None else set()
        if not registered or column.lower() in registered:
            return err
    return ColumnNotFound(column, names)


@dataclass(frozen=True)
class ResultLimits:
    """结果上限，只给 MCP 模型通道（JSON-RPC）用：结果整个进模型上下文，要防撑爆。

    脚本通道（REST /mcp/v1/<tool>）、对外取数接口与后台试跑不传：默认行数沿用
    ``default_limit``、不按大小截断——结果进脚本内存或文件，不该受模型上下文的约束。
    """

    default_limit: int
    max_bytes: int
    max_cell_chars: int

    @classmethod
    def for_mcp(cls) -> ResultLimits:
        cfg = get_config().business_limits
        return cls(cfg.mcp_default_limit, cfg.mcp_max_result_bytes, cfg.mcp_max_cell_chars)


_CUT_HINT = {
    "row_limit": "结果达到行数上限，后面可能还有数据：加 WHERE 过滤、先 GROUP BY 聚合，或确实需要明细时显式写更大的 LIMIT。",
    "size_limit": "结果超过大小上限，只返回了前面的完整行：减少列、去掉长文本列、加过滤条件或先聚合。",
}

#: 截断时自动查总行数的时限。查不出来不影响主结果，只是 total_rows 为空。
COUNT_TIMEOUT_S = 5.0

_NO_ORDER_NOTE = "SQL 没有 ORDER BY，截下的是任意行，每次可能不一样。"
_EXPORT_NOTE = "用户确实要全量明细时，先告诉用户总量，征得同意后用客户端导出命令（或走 REST 的脚本）存成本地文件，不要分页塞进对话。"
#: 结果不完整时给模型的处理办法。只给一条路：看全貌就聚合或过滤，要明细就导出；
#: 「写更大的 LIMIT」不在其中——那只是把更多行塞进上下文，仍然不是全量。
_CUT_ADVICE = {
    "row_limit": "看全貌改成 GROUP BY 聚合或加过滤条件；只要前 N 行就先 ORDER BY 再写 LIMIT N。",
    "size_limit": "结果超过大小上限：减少列、去掉长文本列、加过滤条件或先聚合。",
}
_USER_LIMIT_HINT = "返回行数等于你写的 LIMIT，后面可能还有；需要更多就调大 LIMIT 或加过滤。"

#: 网关替模型加的上限截断了结果时，只回这么多行样例：截下来的几千行既不能当全量用，
#: 又会把上下文塞满。模型自己写了 LIMIT（没被压）时不抽样，要多少给多少。
MODEL_SAMPLE_ROWS = 50


def _row_cut_meta(row_count: int, effective_limit: int | None) -> dict[str, Any]:
    """不做大小裁剪的通道（REST / 对外接口 / 后台试跑）也给出截断标记。"""
    if effective_limit and row_count >= effective_limit:
        return {"truncated": True, "truncate_reason": "row_limit", "hint": _CUT_HINT["row_limit"]}
    return {"truncated": False, "truncate_reason": None}


async def _count_total(sql: str, dialect: str, source_code: str | None) -> tuple[int | None, bool, int]:
    """查去掉最外层 LIMIT 后的总行数。返回 ``(total, has_order, 耗时毫秒)``；失败或超时 total 为 None。"""
    t0 = time.monotonic()
    try:
        count_sql, has_order = count_rewrite(sql, dialect)
    except Exception:  # noqa: BLE001 — 改写失败只是拿不到总数
        return None, True, 0
    if count_sql is None:
        return None, has_order, 0
    try:
        if source_code is None:
            _, rows = await asyncio.wait_for(execute_select(count_sql), COUNT_TIMEOUT_S)
        else:
            rr = await asyncio.wait_for(execute_remote_select(source_code, count_sql), COUNT_TIMEOUT_S)
            rows = rr.rows
        total = int(rows[0][0]) if rows and rows[0] else None
    except (TimeoutError, VangoghError, ValueError, TypeError, IndexError):
        total = None
    return total, has_order, int((time.monotonic() - t0) * 1000)


def _has_order(sql: str, dialect: str) -> bool:
    try:
        return count_rewrite(sql, dialect)[1]
    except Exception:  # noqa: BLE001 — 判断不了就不多提示
        return True


def _model_cut_notice(
    meta: dict[str, Any], returned: int, total: int | None, has_order: bool, gateway_limited: bool
) -> tuple[dict[str, Any], int | None]:
    """模型通道的截断口径，返回 ``(meta, 只保留前几行)``；第二项为 None 表示行不动。

    口径只有一条：``truncated`` 为 true 就是结果不完整，最前面一定有 warning。
    ``gateway_limited``：行数上限是网关加的（没写 LIMIT 被注入默认值，或写的 LIMIT 被压到
    上限）。用户自己写的 LIMIT 正好取满不算不完整：truncated=false、limit_reached=true。
    """
    reason = meta.get("truncate_reason")
    meta = {k: v for k, v in meta.items() if k != "hint"}
    if reason is None:
        # 没截断：库里的行已经全部取回，总数就是返回行数
        return {**meta, "total_rows": returned}, None
    if reason == "row_limit" and total is not None and total <= returned:
        # 查到了总数，后面其实没有更多：行数恰好等于上限的误报
        return {**meta, "truncated": False, "truncate_reason": None, "total_rows": total}, None
    if reason == "row_limit" and not gateway_limited:
        return {
            **meta, "truncated": False, "truncate_reason": None, "limit_reached": True,
            "total_rows": None, "hint": _USER_LIMIT_HINT,
        }, None
    keep = min(returned, MODEL_SAMPLE_ROWS) if gateway_limited else None
    shown = keep if keep is not None else returned
    head = "结果不完整：" + (f"共 {total} 行" if total is not None else "后面还有更多行") + (
        f"，这里只给前 {shown} 行样例。" if keep is not None else f"，只返回了前 {shown} 行。"
    )
    notes = [head, "不能把它当全量做统计、求和或下结论。", _CUT_ADVICE[reason]]
    if not has_order:
        notes.append(_NO_ORDER_NOTE)
    if total is None:
        notes.append("总行数没统计出来，需要时自己 SELECT COUNT(*)。")
    notes.append(_EXPORT_NOTE)
    return {**meta, "total_rows": total, "warning": "".join(notes)}, keep


def _clip_cell(value: Any, max_chars: int) -> tuple[Any, bool]:
    if isinstance(value, str) and len(value) > max_chars:
        return f"{value[:max_chars]}…（已截断，原长 {len(value)} 字）", True
    return value, False


def apply_result_limits(
    cols: list[str],
    rows: list[Any],
    effective_limit: int | None,
    limits: ResultLimits,
    *,
    mask: Callable[[Any], Any] | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    """按单元格长度和总大小裁剪结果，返回 (rows, 透明度字段)。

    ``mask`` 是逐行脱敏函数：先脱敏再计大小（裁剪只看最终要返回的内容），并且逐行做，
    超出大小预算后剩下的行就不再脱敏、不再序列化——大结果通常只留下几百行。

    这里的 truncated 只是初判（行数顶到生效上限或按大小截掉了行）；最终给模型的口径由
    ``_model_cut_notice`` 定：用户自己写的 LIMIT 取满不算不完整。
    """
    budget = limits.max_bytes - len(json.dumps(cols, ensure_ascii=False, default=str).encode())
    kept: list[Any] = []
    cells_clipped = 0
    size_cut = False
    for row in rows:
        if mask is not None:
            row = mask(row)
        new_row = []
        for v in row:
            nv, clipped = _clip_cell(v, limits.max_cell_chars)
            cells_clipped += clipped
            new_row.append(nv)
        size = len(json.dumps(new_row, ensure_ascii=False, default=str).encode()) + 1
        if size > budget:
            size_cut = True
            break
        budget -= size
        kept.append(new_row)
    row_cut = bool(effective_limit) and len(rows) >= effective_limit
    reason = "size_limit" if size_cut else ("row_limit" if row_cut else None)
    meta: dict[str, Any] = {
        "truncated": reason is not None,
        "truncate_reason": reason,
        "rows_before_cut": len(rows),
        "cells_truncated": cells_clipped,
    }
    if reason:
        meta["hint"] = _CUT_HINT[reason]
    return kept, meta


async def run_guarded_select(
    session: AsyncSession,
    actor: QueryActor,
    acl: RoleACL,
    raw_sql: str,
    tool_name: str,
    *,
    audit_details: dict[str, Any] | None = None,
    limits: ResultLimits | None = None,
) -> dict[str, Any]:
    """SQL 安全校验 → 执行 → 脱敏 → 审计的完整管道。

    成功和失败均写审计日志；异常重新抛出，由上层统一返回 HTTP 错误响应。
    脱敏依据：列元数据中 masked=true 或表整体 sensitivity=sensitive。
    """
    start = time.monotonic()
    cfg = get_config().business_limits
    # except 分支要用它们判断列是否登记过；解析阶段就失败时保持为空
    pre_tables: list[str] = []
    meta_rows: dict[str, TablesMeta] = {}
    try:
        # 方言随数据源：本地业务库按 [business_db] engine，远程源按 [data_source.<code>] dialect。
        # sql_guard 必须用**执行端**的方言解析与生成，所以要先知道 SQL 落在哪个源上：
        # 先宽松地解析一次取表名（只用于选方言与预取 meta），再用选定方言正式校验；
        # 正式校验后按校验结果的表名重新判定数据源，两次结论不一致就拒绝。
        pre_tables = _extract_tables_any_dialect(raw_sql)
        meta_rows = await load_tables_meta(session, pre_tables)
        route_source = _single_source(meta_rows, pre_tables)
        dialect = dialect_for_source(route_source)
        guarded = validate_sql(
            raw_sql,
            acl,
            default_limit=limits.default_limit if limits else cfg.default_limit,
            max_rows=cfg.row_limit,
            dialect=dialect,
            ordered_columns_by_table=(
                {name: ordered_column_names(mr) for name, mr in meta_rows.items()}
                if acl.has_restrictions()
                else None
            ),
        )

        # 数据源路由：source_code 为 NULL/未登记 = 本地业务库，非空 = config.ini
        # [data_source.<code>]。一条 SQL 只允许落在一个源上。
        # 预解析与正式解析的表名集合通常相同，路由沿用预解析结论；只有正式解析多出
        # 预解析没见过的表（极端的跨方言词法构造）时才补查 meta 并重判。
        source_code = route_source
        pre = set(pre_tables)
        missing = [t for t in dict.fromkeys(guarded.tables) if t not in pre]
        if missing or not guarded.tables:
            meta_rows.update(await load_tables_meta(session, missing))
            source_code = _single_source(meta_rows, guarded.tables)
            if dialect_for_source(source_code) != dialect:
                raise CrossSourceJoin({
                    source_label(route_source): sorted(pre),
                    source_label(source_code): sorted(missing),
                })

        raise_if_archived(meta_rows)

        auto_limit_truncated = guarded.auto_limit_truncated
        effective_limit = guarded.effective_limit
        if source_code is None:
            cols, rows = await execute_select(guarded.sql)
        else:
            rr = await execute_remote_select(source_code, guarded.sql)
            cols, rows = rr.columns, rr.rows
            # LIMIT 语义合并：本地注入承载 row_limit 治理（applied 取本地口径）；
            # 截断任一侧发生都算；生效值取两侧更小者。
            auto_limit_truncated = auto_limit_truncated or rr.auto_limit_truncated
            if rr.effective_limit:
                effective_limit = (
                    min(effective_limit, rr.effective_limit)
                    if effective_limit
                    else rr.effective_limit
                )
        latency_ms = int((time.monotonic() - start) * 1000)

        # 敏感列脱敏：按列下标 index 脱敏，避免同名列歧义
        sensitive_col_names: set[str] = set()
        for tbl in guarded.tables:
            mr = meta_rows.get(tbl)
            if not mr:
                continue
            for col in mr.columns_json or []:
                if col.get("masked") or mr.sensitivity == "sensitive":
                    sensitive_col_names.add(col.get("name", ""))
        sensitive_idx = {i for i, c in enumerate(cols) if c in sensitive_col_names}
        mask = None
        if sensitive_idx:
            masker = default_masker()

            def mask(r: Any) -> Any:
                return masker.mask_row(r, sensitive_idx)

        cut_meta: dict[str, Any]
        count_ms = None
        if limits is not None:
            rows, cut_meta = apply_result_limits(cols, rows, effective_limit, limits, mask=mask)
            fetched = cut_meta.pop("rows_before_cut")
            total, has_order = None, True
            gateway_limited = guarded.auto_limit_applied or auto_limit_truncated
            if cut_meta["truncated"]:
                row_hit = bool(effective_limit) and fetched >= effective_limit
                if row_hit and gateway_limited:
                    # 只在上限是网关加的时候才查总数：用户自己写 LIMIT 10 看样例很常见，
                    # 每次都去 COUNT 整张表是白给业务库加压
                    total, has_order, count_ms = await _count_total(guarded.sql, dialect, source_code)
                else:
                    if not row_hit:  # 只按大小截断：库里的行已经全部取回，总数已知
                        total = fetched
                    has_order = _has_order(guarded.sql, dialect)
            cut_meta, keep = _model_cut_notice(cut_meta, len(rows), total, has_order, gateway_limited)
            if keep is not None:
                rows = rows[:keep]
            # LIMIT 内部细节只进审计，不给模型：truncated / warning 已经说清结果完不完整，
            # 多给几个意思相近的布尔值只会让模型读错（auto_limit_truncated=false 却 truncated=true）
            audit_details = {
                **(audit_details or {}),
                "auto_limit_applied": guarded.auto_limit_applied,
                "auto_limit_truncated": auto_limit_truncated,
                "effective_limit": effective_limit,
                "rows_fetched": fetched,
            }
        else:
            if mask is not None:
                rows = [mask(r) for r in rows]
            cut_meta = _row_cut_meta(len(rows), effective_limit)

        # 远程查询在审计里留可追溯锚点（request_id 可与远端审计对账）
        details = (
            {**(audit_details or {}), "data_source": rr.audit_meta(source_code)}
            if source_code
            else audit_details
        )
        if count_ms is not None:
            details = {**(details or {}), "count_ms": count_ms}
        await write_audit(
            session,
            token_hash=actor.token_hash,
            role_pack_id=actor.role_pack_id,
            role_code=actor.role_code,
            tool=tool_name,
            payload=guarded.sql,
            tables=guarded.tables,
            ok=True,
            err_code=None,
            latency_ms=latency_ms,
            rows_returned=len(rows),
            # 记实际执行的 SQL（守卫改写/注入 LIMIT 之后的版本）
            details=with_sql(details, guarded.sql),
            data_app_id=actor.data_app_id,
        )
        # 截断信息放在最前：结果很长时模型先看到「不完整」，不会读完一大片行才发现
        warning = cut_meta.pop("warning", None)
        out: dict[str, Any] = {
            **({"warning": warning} if warning else {}),
            **cut_meta,
            "columns": cols,
            "rows": rows,
            "row_count": len(rows),
        }
        if limits is None:
            # 脚本通道保留 LIMIT 透明度字段：导出脚本据此判断要不要分批
            out.update({
                "elapsed_ms": latency_ms,
                "auto_limit_applied": guarded.auto_limit_applied,
                "auto_limit_truncated": auto_limit_truncated,
                "effective_limit": effective_limit,
            })
        if source_code:
            # 新鲜度透传（远端数据可能晚于入库真相）：stale_months 非空时，
            # 调用方应对相关月份的数字保持保留态度。
            out["source_meta"] = rr.response_meta(source_code)
        return out
    except VangoghError as raw:
        err = _reclassify_denied_column(raw, acl)
        err = _reclassify_unknown_column(err, meta_rows, pre_tables)
        # 失败路径也必须写审计，便于安全审计人员追查越权尝试
        latency_ms = int((time.monotonic() - start) * 1000)
        await write_audit(
            session,
            token_hash=actor.token_hash,
            role_pack_id=actor.role_pack_id,
            role_code=actor.role_code,
            tool=tool_name,
            payload=raw_sql,
            tables=None,
            ok=False,
            err_code=err.code,
            latency_ms=latency_ms,
            details=with_sql(audit_details, raw_sql),
            data_app_id=actor.data_app_id,
        )
        # 裸 `raise` 重抛的是原始对象，会把重分类结果丢掉；所以只在没重分类时才裸抛。
        if err is raw:
            raise
        raise err from raw


async def list_tables_for_acl(
    session: AsyncSession, acl: RoleACL
) -> list[dict[str, Any]]:
    """列出 ACL 内所有业务表元数据（不含字段明细）；MCP 与对外 API 共用。

    每条响应可携带 `warnings: [{kind, message}]`，kind 取值：
    - "unregistered_meta"：ACL 注册了但 TablesMeta 表里查不到元数据（ACL 与 meta 漂移）
    保留 list 形式便于将来扩展更多 kind（如 "unreadable" / "renamed"）。
    """
    if not acl.allowed_tables:
        return []
    acl_table_names = list(acl.allowed_tables.keys())
    by_name = await load_tables_meta(session, acl_table_names)
    out: list[dict[str, Any]] = []
    for name in acl_table_names:
        r = by_name.get(name)
        if r is not None and not r.enabled:
            continue  # 已下线：不再列给模型（查询也会被拒）
        if r is None:
            out.append({
                "name": name,
                "description": "",
                "sensitivity": "internal",
                "source": LOCAL_SOURCE,
                "warnings": [{
                    "kind": "unregistered_meta",
                    "message": (
                        f"表 {name} 在 {acl.role_code} 的 ACL 中但 TablesMeta 无元数据；"
                        "ACL 与 meta 漂移"
                    ),
                }],
            })
            continue
        out.append({
            "name": r.name,
            "description": r.description or "",
            "sensitivity": r.sensitivity,
            # 来源感知：local = 本地业务库，其余为 config [data_source.<code>] 的 code
            "source": source_label(r.source_code),
            "warnings": [],
        })
    return out


async def describe_table_for_acl(
    session: AsyncSession, acl: RoleACL, table: str
) -> dict[str, Any]:
    """返回指定表的字段元数据，列已按 ACL 黑名单过滤；MCP 与对外 API 共用。

    列可见性是安全语义——两条链路必须走同一份实现，避免暴露口径分叉。
    """
    if not acl.table_allowed(table):
        raise ForbiddenTable(table, acl.role_code, list(acl.allowed_tables))
    row = (await load_tables_meta(session, [table])).get(table)
    if row is None:
        raise TableNotFound(table, where="元数据")
    raise_if_archived({table: row})
    # 黑名单语义：默认展示全部列，仅隐藏被 "!col" 显式禁查的列
    denied = acl.denied_columns(table)
    visible_cols = [c for c in (row.columns_json or []) if c.get("name") not in denied]
    return {
        "name": row.name,
        "schema": row.schema_name,
        "sensitivity": row.sensitivity,
        "description": row.description or "",
        "source": source_label(row.source_code),
        "columns": visible_cols,
    }


def raise_if_archived(meta_rows: dict[str, TablesMeta]) -> None:
    """已下线的表显式拒绝。不能靠「查不到 meta」——meta 缺失会回落本地业务库静默走错源。"""
    archived = sorted(n for n, mr in meta_rows.items() if not mr.enabled)
    if archived:
        raise TableArchived(archived)


async def load_tables_meta(
    session: AsyncSession, names: Iterable[str]
) -> dict[str, TablesMeta]:
    """按表名批量取表元数据，返回 {name: row}。

    本文件此前有四处各写一遍这段查询 + by_name 字典。列可见性是安全语义——
    "哪些列算存在"必须只有一份读法，否则会出现"describe_table 说这列不存在，
    但渲染器允许你 GROUP BY 它"这类口径分叉。
    """
    names = sorted(set(names))
    if not names:
        return {}
    rows = (
        await session.execute(select(TablesMeta).where(TablesMeta.name.in_(names)))
    ).scalars().all()
    return {r.name: r for r in rows}


def ordered_column_names(row: TablesMeta) -> list[str]:
    """一张表按定义顺序的列名（受限表重写展开显式列清单用）。"""
    return [str(col["name"]) for col in (row.columns_json or []) if col.get("name")]


def dialect_for_source(source_code: str | None) -> str:
    """数据源 → sql_guard 方言。本地业务库随所选引擎；远程源读配置，缺省 DuckDB。"""
    if source_code is None:
        return business_store.dialect()
    ds = get_config().data_sources.get(source_code)
    return ds.dialect if ds is not None else REMOTE_DEFAULT_DIALECT


def _extract_tables_any_dialect(sql: str) -> list[str]:
    """宽松取表名：先按本地业务库方言，失败再依次试各远程源的方言。

    只用于选方言与预取表元数据，**不是**安全边界——正式的 ACL 判定在随后按选定方言
    执行的 ``validate_sql`` 里完成。都解析失败时抛本地方言的错误（本地是主场景）。
    """
    remotes = [ds.dialect for ds in get_config().data_sources.values()]
    first: SqlParseFailed | None = None
    for dialect in dict.fromkeys([business_store.dialect(), *remotes, REMOTE_DEFAULT_DIALECT]):
        try:
            return extract_table_names(sql, dialect=dialect)
        except SqlParseFailed as e:
            first = first or e
        except VangoghError:
            if first is None:
                raise
    assert first is not None
    raise first from None


def _single_source(meta_rows: dict[str, TablesMeta], tables: Iterable[str]) -> str | None:
    """表集合所属的唯一数据源（None = 本地业务库）；跨源抛 CrossSourceJoin。"""
    by_source: dict[str | None, list[str]] = {}
    for tbl in dict.fromkeys(tables):  # 去重保序（tables 可能含重复引用）
        mr = meta_rows.get(tbl)
        by_source.setdefault(mr.source_code if mr else None, []).append(tbl)
    if len(by_source) > 1:
        raise CrossSourceJoin({source_label(src): tbls for src, tbls in by_source.items()})
    return next(iter(by_source), None)


def column_names(row: TablesMeta) -> set[str]:
    """一张表的列名集合。跳过空名，统一成 str。"""
    return set(ordered_column_names(row))


async def _build_render_policy(session: AsyncSession, acl: RoleACL) -> RenderPolicy:
    """按角色 ACL + 表元数据算出这次渲染可用的标识符（列名）白名单。

    为什么正向列宇宙来自 ``TablesMeta.columns_json`` 而不是 ``acl.allowed_columns``：
    后者是**纯黑名单**语义（见 sql_guard.RoleACL 的类注释与 gateway/acl._rows_to_acl）
    ——普通列名、``"*"``、空列表都不构成限制，只有 ``"!col"`` 才禁列。所以它给不出
    "这个角色能看哪些列"的正向清单。``describe_table_for_acl`` 早就是这个用法。

    禁列取**全局并集**而非按表分别扣除，原因是结构性的而非权衡：``RenderPolicy`` 是
    一个平铺的名字集合，而 ``lint_template`` 只解析 Jinja AST、**从不 parse SQL 正文**
    ——渲染层根本不知道 ``{{ c }}`` 将来会挂到哪张表上，"按表扣除"在这一层不可表达。
    并集是唯一 fail-closed 的写法。

    它顺带也让被禁列名进不了白名单。但这只覆盖"列名"形态——子查询与 UNION 那类**结构
    注入**靠的是 ``_check_identifier`` 的字符集正则，禁列并集对它们毫无作用。渲染层的
    防线与 sql_guard 的列 ACL / 受限表重写各管一段，不要因为闸门变强就
    放松这里。
    """
    tables = sorted(acl.allowed_tables)
    meta = await load_tables_meta(session, tables)
    universe: set[str] = set()
    for row in meta.values():
        universe |= column_names(row)
    denied: set[str] = set()
    for tbl in tables:
        denied |= acl.denied_columns(tbl)

    tr = get_config().template_render
    return RenderPolicy(
        allowed_identifiers=frozenset(universe - denied),
        denied_identifiers=frozenset(denied),
        max_array_items=tr.max_array_items,
        max_rendered_chars=tr.max_rendered_chars,
        strict_unknown_params=tr.strict_unknown_params,
        jinja_enabled=tr.jinja_enabled,
    )


async def render_template(
    session: AsyncSession,
    acl: RoleACL,
    tpl_sql: str,
    params: dict[str, Any],
    *,
    params_schema: list[dict[str, Any]] | None = None,
    template_code: str = "<inline>",
) -> str:
    """sql_template 正文 → 可执行 SQL。三条取数链路的唯一渲染收口点。

    两种语法模式互斥（见 template_render.detect_mode）：
    * 纯 ``:name`` 模板走 legacy 路径，行为与历史实现一致；
    * 含 Jinja2 构造的模板走沙箱渲染 + 参数白名单校验。

    渲染结果随后仍经过 validate_sql 二次检查——但**不要**把 validate_sql 当作参数
    注入的防线：它只做绝对 ACL 合规，不与模板原始结构比对。真正的防线是本函数里的
    字面量转义（值位置）与标识符白名单（列名位置）。
    """
    tr = get_config().template_render
    base_policy = RenderPolicy(
        max_array_items=tr.max_array_items,
        max_rendered_chars=tr.max_rendered_chars,
        strict_unknown_params=tr.strict_unknown_params,
        jinja_enabled=tr.jinja_enabled,
    )
    policy = base_policy

    # 只有真的会用到"角色可见列"白名单时才去查 tables_meta。legacy 老模板与
    # "标识符参数全都自带 enum"的模板都不需要它——白查一次是纯浪费（一次 MySQL
    # round-trip + 把几百个列名铺成 set）。analyze 带缓存，这里问一次几乎免费。
    if detect_mode(tpl_sql or "") == "jinja" and tr.jinja_enabled:
        plan, _ = analyze(tpl_sql, params_schema, template_code=template_code)
        if identifier_whitelist_needed(plan):
            policy = await _build_render_policy(session, acl)

    return render_sql(
        tpl_sql,
        params,
        params_schema,
        policy,
        template_code=template_code,
    )


async def render_template_row(
    session: AsyncSession,
    acl: RoleACL,
    row: SqlTemplate,
    params: dict[str, Any],
) -> str:
    """从 SqlTemplate 行渲染——三条取数链路都该走这个入口。

    三个调用点手里握的都是同一个 ORM 对象，此前各自从它身上拆 ``sql`` /
    ``params_schema`` / ``template_code`` 再传进来。拆开传已经造成过不一致
    （dry-run 链路的 ACL 加载时序一度与另两条相反），而且 ``template_code`` 三处
    各自用的是调用方入参而不是权威的 ``row.code``。收口后这些自动统一。

    ``params_schema`` 取 row（与 ``row.sql`` 同源同鲜度），**不取 manifest 里的
    params 快照**：角色包版本落后时快照会与模板正文漂移，用漂移的 schema 判定
    标识符位置是危险的。
    """
    return await render_template(
        session,
        acl,
        row.sql,
        params,
        params_schema=row.params_schema or [],
        template_code=row.code,
    )
