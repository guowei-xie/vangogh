"""远程数据源的后台服务：清单/健康检查/表结构对比/元数据同步。

config.ini ``[data_source.*]`` 是数据源的唯一真源——本服务不提供任何"改数据源"
能力，只做三件事：
1. 把 config 段投影成后台可见的清单（**永不下发 api_key**，只给已配置布尔）；
2. 调远端 /me、/tables、/tables/{name} 做健康检查与结构对比（diff 直接回应
   c_N 动态列漂移：远端新增类别后，后台能看到列级差异并提示重同步）；
3. 把远端表结构 upsert 进 ``tables_meta``（source_code=段 code）。这是远程表
   进入 ACL / 模板列白名单 / 脱敏体系的唯一入口。
4. admin 进程内按 ``auto_sync_interval_min`` 周期重同步**已登记**表（见
   :func:`run_auto_sync_loop`）：远端动态列与列口径变更自动落地；远端新表的
   接入仍是人工决策，不自动拉进来。

同名防御：``tables_meta`` 主键是裸表名，一张表只能属于一个来源。同步遇到
同名但来源不同（含本地 NULL）的存量行时**跳过并报 conflict**，绝不覆盖——
文档口径是"远端表名与本地表名冲突时该表不可接入"。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.config import get_config
from vangogh.common.db import get_session_factory
from vangogh.common.errors import (
    DataNotReady,
    DataSourceUnavailable,
    VangoghError,
    RateLimited,
)
from vangogh.common.logging import get_logger
from vangogh.common.models import TablesMeta
from vangogh.common.timebase import now_utc
from vangogh.gateway.audit import write_audit
from vangogh.gateway.query_service import column_names, load_tables_meta, source_label
from vangogh.gateway.remote_source import (
    fetch_me,
    fetch_remote_table_schema,
    fetch_remote_tables,
)

log = get_logger("remote_source_sync")

# 进程启动后先等一会儿再跑第一轮，避开启动期的连接池/远端冷启动
_AUTO_SYNC_INITIAL_DELAY_SEC = 60

# 远端按应用限流（如 5 次/秒），diff / sync 是 1 次 /tables + 逐表 /tables/{name}
# 连发，多选几张表就会撞限流。被限流时按 retry_after 等一下再取，单次等待封顶，
# 免得分钟级限流让一次后台请求挂太久。
_RATE_LIMIT_RETRIES = 3
_RATE_LIMIT_MAX_WAIT_SEC = 10


async def _fetch_schema(code: str, name: str) -> dict[str, Any]:
    for attempt in range(_RATE_LIMIT_RETRIES + 1):
        try:
            return await fetch_remote_table_schema(code, name)
        except RateLimited as e:
            if attempt == _RATE_LIMIT_RETRIES:
                raise
            await asyncio.sleep(min(e.retry_after, _RATE_LIMIT_MAX_WAIT_SEC))
    raise AssertionError("unreachable")


async def list_sources(session: AsyncSession) -> list[dict[str, Any]]:
    """config 里全部数据源段的投影 + 每源已同步表数。"""
    sources = get_config().data_sources
    counts: dict[str, int] = {}
    if sources:
        rows = (
            await session.execute(
                select(TablesMeta.source_code, func.count())
                .where(TablesMeta.source_code.in_(list(sources)), TablesMeta.enabled.is_(True))
                .group_by(TablesMeta.source_code)
            )
        ).all()
        counts = dict(rows)
    return [
        {
            "code": code,
            "base_url": cfg.base_url,
            "enabled": cfg.enabled,
            "api_key_configured": bool(cfg.api_key or cfg.api_key_file),
            "timeout_sec": cfg.timeout_sec,
            "max_response_mb": cfg.max_response_mb,
            "synced_tables": counts.get(code, 0),
        }
        for code, cfg in sorted(sources.items())
    ]


async def source_health(code: str) -> dict[str, Any]:
    """调远端 /me：应用信息、可查表、生效限流与查询限制。失败原样抛 VangoghError。"""
    return {"code": code, "me": await fetch_me(code)}


def _map_remote_columns(
    remote_cols: list[dict[str, Any]],
    existing_cols: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """远端列字典 → columns_json 形态。

    映射：label → cn_name、description → semantic（远端是这两项的口径权威，
    每次同步覆盖）；cost_side 作额外键保留（tables_md 渲染只取固定键，多余键
    无害且信息不丢）。``masked`` 是**本地治理标记**，远端没有这个概念——
    重同步必须保留运营手工打的脱敏标记，否则一次同步就把敏感列裸奔了。
    """
    masked_locally = {
        c.get("name") for c in (existing_cols or []) if c.get("masked")
    }
    out: list[dict[str, Any]] = []
    for rc in remote_cols:
        col: dict[str, Any] = {
            "name": rc.get("name") or "",
            "type": rc.get("type") or "",
            "cn_name": rc.get("label") or "",
            "semantic": rc.get("description") or "",
            "masked": (rc.get("name") in masked_locally),
            "nullable": True,
        }
        if rc.get("cost_side"):
            col["cost_side"] = rc["cost_side"]
        out.append(col)
    return out


def _is_own_archived(row: TablesMeta, code: str) -> bool:
    """本源登记、已被运营下线：对比标 archived、不算远端下架信号、同步不复活。"""
    return row.source_code == code and not row.enabled


async def diff_tables(session: AsyncSession, code: str) -> dict[str, Any]:
    """远端可查表 vs 本地 TablesMeta（source_code=code）的结构对比。

    返回：
    - tables: 逐表 {name, description, row_count, status, columns_added,
      columns_removed}；status ∈ new（远端有本地无）/ synced / drifted（列有差异）
      / conflict（本地同名但来源不同，不可接入）/ not_ready（远端已列出但底表尚未建成，
      如远端新开放的表要等下一次整跑）/ archived（本地已下线，不再同步）
    - local_only: 本地登记为本源且在用、远端已不可查的表名（远端下架/改名信号，
      运营据此人工下线；已下线的表不再列入）
    """
    remote_tables = [t for t in await fetch_remote_tables(code) if t.get("name")]
    remote_names = {t["name"] for t in remote_tables}
    # 远端同名表 + 本源存量表（算 local_only 用）一次查回
    rows = (
        await session.execute(
            select(TablesMeta).where(
                or_(TablesMeta.name.in_(remote_names), TablesMeta.source_code == code)
            )
        )
    ).scalars().all()
    local_rows = {r.name: r for r in rows}
    own_names = {
        n for n, r in local_rows.items() if r.source_code == code and r.enabled
    }

    out_tables: list[dict[str, Any]] = []
    for t in remote_tables:
        name = t["name"]
        row = local_rows.get(name)
        entry: dict[str, Any] = {
            "name": name,
            "description": t.get("description") or "",
            "row_count": t.get("row_count"),
            "columns_added": [],
            "columns_removed": [],
        }
        if row is None:
            entry["status"] = "new"
        elif _is_own_archived(row, code):
            entry["status"] = "archived"
        elif row.source_code != code:
            entry["status"] = "conflict"
            entry["conflict_with"] = source_label(row.source_code)
        else:
            try:
                schema = await _fetch_schema(code, name)
            except DataNotReady:
                entry["status"] = "not_ready"
                out_tables.append(entry)
                continue
            remote_cols = {
                c.get("name") for c in (schema.get("columns") or []) if c.get("name")
            }
            local_cols = column_names(row)
            entry["columns_added"] = sorted(remote_cols - local_cols)
            entry["columns_removed"] = sorted(local_cols - remote_cols)
            entry["status"] = (
                "drifted"
                if entry["columns_added"] or entry["columns_removed"]
                else "synced"
            )
        out_tables.append(entry)

    local_only = sorted(own_names - remote_names)
    return {"code": code, "tables": out_tables, "local_only": local_only}


async def sync_tables(
    session: AsyncSession, code: str, tables: list[str] | None = None
) -> dict[str, Any]:
    """把远端表结构 upsert 进 TablesMeta；tables 缺省 = 远端全部可查表。

    - 新表：source_code=code、sensitivity 用默认 internal；
    - 已是本源的表：覆盖 columns_json（保留本地 masked 标记）与 description，
      刷 last_synced_at；**不覆盖 sensitivity**（本地治理值）；
    - 同名但来源不同：跳过，进 conflicts；
    - 远端已列出但底表尚未建成（DATA_NOT_READY）：跳过，进 not_ready，不拖垮其余表；
    - 本地已下线的表：跳过，进 skipped_archived（同步不把它复活成在用，要用先去恢复）。
    返回 {upserted: [{name, columns_added, columns_removed}], conflicts, not_found, not_ready,
    skipped_archived}。
    """
    remote_names = {t["name"] for t in await fetch_remote_tables(code) if t.get("name")}
    if tables:
        not_found = sorted(set(tables) - remote_names)
        targets = [t for t in tables if t in remote_names]
    else:
        not_found = []
        targets = sorted(remote_names)
    if not targets and not_found:
        raise DataSourceUnavailable(
            code, f"指定的表在远端不可查: {', '.join(not_found)}"
        )

    now = now_utc()
    existing = await load_tables_meta(session, targets)
    upserted: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    not_ready: list[str] = []
    skipped_archived: list[str] = []
    for name in targets:
        row = existing.get(name)
        if row is not None and _is_own_archived(row, code):
            skipped_archived.append(name)
            continue
        if row is not None and row.source_code != code:
            conflicts.append(
                {"name": name, "conflict_with": source_label(row.source_code)}
            )
            continue
        try:
            schema = await _fetch_schema(code, name)
        except DataNotReady:
            not_ready.append(name)
            continue
        remote_cols = schema.get("columns") or []
        old_cols = row.columns_json if row is not None else []
        new_columns = _map_remote_columns(remote_cols, old_cols)
        old_names = column_names(row) if row is not None else set()
        new_names = {c["name"] for c in new_columns if c["name"]}
        if row is None:
            row = TablesMeta(
                name=name,
                schema_name=None,
                description=schema.get("description") or "",
                sensitivity="internal",
                columns_json=new_columns,
                source_code=code,
                last_synced_at=now,
            )
            session.add(row)
        else:
            row.columns_json = new_columns
            row.description = schema.get("description") or row.description
            row.last_synced_at = now
        upserted.append(
            {
                "name": name,
                "columns_added": sorted(new_names - old_names),
                "columns_removed": sorted(old_names - new_names),
            }
        )
    await session.flush()
    return {
        "code": code,
        "upserted": upserted,
        "conflicts": conflicts,
        "not_found": not_found,
        "not_ready": not_ready,
        "skipped_archived": skipped_archived,
    }


async def auto_sync_source(code: str) -> dict[str, Any] | None:
    """重同步本源**已登记**的全部表，成败两路落审计；返回 sync 结果，跳过/失败返回 None。

    每轮都整列重写而不是先 diff 再决定：diff 只比列名增删，远端只改 label /
    description 时看不出来，整列重写才能把口径变更带进来。本地 masked /
    sensitivity 由 :func:`sync_tables` 保留。远端已不可查的表只报 not_found、
    不删本地元数据——下架与否交给人判断；已登记的表**全部**不可查时 sync_tables
    直接抛错，本轮按失败落审计。

    失败处理：``VangoghError``（远端不可达 / 鉴权 / 表全部不可查等）在这里落 ok=False 审计并返回
    None；其他异常（如数据库错误）照常上抛，由 :func:`run_auto_sync_loop` 吞掉并只记
    ``remote_source_auto_sync_crashed`` 日志、不落审计——两路都不会拖垮 admin 进程。
    """
    started = time.monotonic()
    details: dict[str, Any] = {"actor": "system:auto_sync", "source_code": code}
    async with get_session_factory()() as session:
        names = sorted(
            (
                await session.execute(
                    select(TablesMeta.name).where(
                        TablesMeta.source_code == code, TablesMeta.enabled.is_(True)
                    )
                )
            ).scalars().all()
        )
        if not names:
            log.info("remote_source_auto_sync_skipped", source_code=code, reason="no_tables")
            return None
        try:
            result = await sync_tables(session, code, names)
        except VangoghError as e:
            await session.rollback()
            log.warning("remote_source_auto_sync_failed", source_code=code, err_code=e.code)
            await write_audit(
                session,
                token_hash=None,
                role_pack_id=None,
                tool="admin.data_source.auto_sync",
                payload=code,
                tables=names,
                ok=False,
                err_code=e.code,
                latency_ms=int((time.monotonic() - started) * 1000),
                details=details,
            )
            return None

        drifted = [
            u for u in result["upserted"] if u["columns_added"] or u["columns_removed"]
        ]
        for u in drifted:
            log.info(
                "remote_source_auto_sync_drift",
                source_code=code,
                table=u["name"],
                columns_added=u["columns_added"],
                columns_removed=u["columns_removed"],
            )
        if result["not_found"]:
            log.warning(
                "remote_source_auto_sync_not_found",
                source_code=code,
                tables=result["not_found"],
            )
        if result["not_ready"]:
            log.warning(
                "remote_source_auto_sync_not_ready",
                source_code=code,
                tables=result["not_ready"],
            )
        details.update(
            upserted=len(result["upserted"]),
            drifted=drifted,
            conflicts=[c["name"] for c in result["conflicts"]],
            not_found=result["not_found"],
            not_ready=result["not_ready"],
        )
        # 审计与元数据更新同一次 commit
        await write_audit(
            session,
            token_hash=None,
            role_pack_id=None,
            tool="admin.data_source.auto_sync",
            payload=code,
            tables=[u["name"] for u in result["upserted"]],
            ok=True,
            err_code=None,
            latency_ms=int((time.monotonic() - started) * 1000),
            rows_returned=len(result["upserted"]),
            details=details,
        )
        return result


async def run_auto_sync_loop(code: str, interval_min: int) -> None:
    """admin lifespan 里为每个启用的源起一个：首轮延迟后按周期调 auto_sync_source。"""
    await asyncio.sleep(_AUTO_SYNC_INITIAL_DELAY_SEC)
    while True:
        try:
            await auto_sync_source(code)
        except Exception:  # noqa: BLE001 — 后台任务吞掉一切异常，下一轮继续
            log.exception("remote_source_auto_sync_crashed", source_code=code)
        await asyncio.sleep(interval_min * 60)
