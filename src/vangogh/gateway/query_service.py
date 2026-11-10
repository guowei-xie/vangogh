"""只读查询的共享执行管道：校验 → 执行 → 脱敏 → 审计。

MCP 工具（run_query / run_template_sql）、对外取数服务（/api/v1）与后台试跑
（admin data_apps dry-run）三条链路共用本模块，保证防护强度与审计口径一致。
调用方身份用 QueryActor 表达，与 TokenCtx / RolePack / DataApp 等具体实体解耦。
"""
from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.config import get_config
from vangogh.common.errors import (
    CrossSourceJoin,
    ForbiddenColumn,
    ForbiddenTable,
    VangoghError,
    TableArchived,
    TableNotFound,
)
from vangogh.common.masking import default_masker
from vangogh.common.models import SqlTemplate, TablesMeta
from vangogh.common.sql_guard import RoleACL, extract_table_names, validate_sql
from vangogh.common.template_render import (
    RenderPolicy,
    analyze,
    detect_mode,
    identifier_whitelist_needed,
    render_sql,
)
from vangogh.gateway.audit import write_audit
from vangogh.gateway.business_db import execute_select
from vangogh.gateway.remote_source import execute_remote_select

# tables_meta.source_code 的对外投影：NULL/未登记 = 本地 DuckDB。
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

    受限表重写把禁列从子查询的输出里剔掉，于是引擎报的是 BinderException →
    ``BACKEND_COLUMN_MISSING``。那个错误对调用方是**误导性**的：agent 会以为自己列名
    写错了，然后换着花样重试同一个被禁的字段，既浪费配额又永远试不出来。

    这里认出"它其实在本角色的禁列里"，改抛 ``FORBIDDEN_COLUMN``——与检查层（能判出列
    归属时直接抛的那个）口径一致，调用方拿到的始终是"这是权限问题，别再试了"。

    只对本地 DuckDB 路径有效：远程源的错误映射（``remote_source._translate_remote_error``）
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


async def run_guarded_select(
    session: AsyncSession,
    actor: QueryActor,
    acl: RoleACL,
    raw_sql: str,
    tool_name: str,
    *,
    audit_details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """SQL 安全校验 → 执行 → 脱敏 → 审计的完整管道。

    成功和失败均写审计日志；异常重新抛出，由上层统一返回 HTTP 错误响应。
    脱敏依据：列元数据中 masked=true 或表整体 sensitivity=sensitive。
    """
    start = time.monotonic()
    cfg = get_config().business_duckdb
    try:
        # 配了禁列 / 行过滤的角色，表元数据必须在 validate_sql **之前**拿到：受限表重写
        # 要用 columns_json 给禁列取交集（陈旧的 "!已下线列" 才能退化为 no-op 而不是炸在
        # Binder 上）。为此要先轻量 parse 一次取表名。
        #
        # 但绝大多数角色两者都没配，那次 parse 与那次查询对它们纯属废工，还会让越权 SQL
        # 也先打一次 MySQL。所以先问一句 O(表数) 的 has_restrictions()，无限制就走回
        # "先校验、再按结果查 meta" 的原顺序。两条路径的 meta 都只查一次。
        if acl.has_restrictions():
            meta_rows = await load_tables_meta(session, extract_table_names(raw_sql))
            guarded = validate_sql(
                raw_sql,
                acl,
                default_limit=cfg.default_limit,
                max_rows=cfg.row_limit,
                columns_by_table={
                    name: column_names(mr) for name, mr in meta_rows.items()
                },
            )
        else:
            guarded = validate_sql(
                raw_sql,
                acl,
                default_limit=cfg.default_limit,
                max_rows=cfg.row_limit,
            )
            meta_rows = await load_tables_meta(session, guarded.tables)

        raise_if_archived(meta_rows)

        # 数据源路由：source_code 为 NULL/未登记 = 本地 DuckDB（保持既有行为），
        # 非空 = config.ini [data_source.<code>]。一条 SQL 只允许落在一个源上。
        by_source: dict[str | None, list[str]] = {}
        for tbl in dict.fromkeys(guarded.tables):  # 去重保序（tables 可能含重复引用）
            mr = meta_rows.get(tbl)
            by_source.setdefault(mr.source_code if mr else None, []).append(tbl)
        if len(by_source) > 1:
            raise CrossSourceJoin(
                {source_label(src): tbls for src, tbls in by_source.items()}
            )
        source_code = next(iter(by_source), None)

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

        # 敏感列脱敏（PRD §12.2）：按列下标 index 脱敏，避免同名列歧义
        sensitive_col_names: set[str] = set()
        for tbl in guarded.tables:
            mr = meta_rows.get(tbl)
            if not mr:
                continue
            for col in mr.columns_json or []:
                if col.get("masked") or mr.sensitivity == "sensitive":
                    sensitive_col_names.add(col.get("name", ""))
        sensitive_idx = {i for i, c in enumerate(cols) if c in sensitive_col_names}
        if sensitive_idx:
            masker = default_masker()
            rows = [masker.mask_row(r, sensitive_idx) for r in rows]

        # 远程查询在审计里留可追溯锚点（request_id 可与远端审计对账）
        details = (
            {**(audit_details or {}), "data_source": rr.audit_meta(source_code)}
            if source_code
            else audit_details
        )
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
            details=details,
            data_app_id=actor.data_app_id,
        )
        out: dict[str, Any] = {
            "columns": cols,
            "rows": rows,
            "row_count": len(rows),
            "elapsed_ms": latency_ms,
            # LIMIT 透明度：让调用方明确知道结果是否被自动注入/截断的 LIMIT 影响。
            # row_count == effective_limit 时基本意味着结果被截断，模型应换更窄的过滤再查。
            "auto_limit_applied": guarded.auto_limit_applied,
            "auto_limit_truncated": auto_limit_truncated,
            "effective_limit": effective_limit,
        }
        if source_code:
            # 新鲜度透传（远端数据可能晚于入库真相）：stale_months 非空时，
            # 调用方应对相关月份的数字保持保留态度。
            out["source_meta"] = rr.response_meta(source_code)
        return out
    except VangoghError as raw:
        err = _reclassify_denied_column(raw, acl)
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
            details=audit_details,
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
            # 来源感知：local = 本地 DuckDB，其余为 config [data_source.<code>] 的 code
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
        raise ForbiddenTable(table, acl.role_code)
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
    """已下线的表显式拒绝。不能靠「查不到 meta」——meta 缺失会回落本地 DuckDB 静默走错源。"""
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


def column_names(row: TablesMeta) -> set[str]:
    """一张表的列名集合。跳过空名，统一成 str。"""
    return {
        str(col["name"]) for col in (row.columns_json or []) if col.get("name")
    }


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
    防线与 sql_guard 的列 ACL / 受限表重写各管一段（PRD §7.2.4），不要因为闸门变强就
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
