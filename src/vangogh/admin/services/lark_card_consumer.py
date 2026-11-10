"""飞书卡片回调消费端（WebSocket 长连接，仅 admin 进程）。

飞书长连接是私有 protobuf 帧协议，必须用 lark-oapi SDK；`ws.Client.start()` 是
阻塞式（SDK 内部自建事件循环 run_forever），所以放 daemon 线程里跑，随进程退出。
lark_oapi 的 import 全部收在本模块内 lazy 加载——未启用推送时 admin 进程不引入
同步 SDK 栈，单测也无需安装真实建连。

**DB / event loop 亲和性**：aiomysql 连接绑定创建它的 loop，全局 engine/pool 属于
uvicorn 主 loop；WS 线程自带另一个 loop，绝不可直接碰 DB。回调处理统一用
`run_coroutine_threadsafe` 把协程调度回主 loop 执行，WS 线程只同步等结果——
飞书回调有 3 秒死线，超时返回兜底 toast。

权限模型（无 AdminPrincipal，做等价校验）：open_id 反查 active AdminUser；
超管（is_super / 命中 config super_open_ids）全量放行；否则须聚合权限含
feedback.write，数据域取 RolePackOperator 绑定（无绑定 = 全量，与
AdminPrincipal.scoped_role_pack_id 语义一致）。兜底接收人收卡仅代表知悉，
点击仍走同一校验，不开特权通道。
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from sqlalchemy import select

from vangogh.admin.auth import aggregate_permissions
from vangogh.admin.services import feedback_approval_svc
from vangogh.common import lark_notify
from vangogh.common.config import get_config
from vangogh.common.errors import VangoghError
from vangogh.common.lark_card import parse_resolve_form_value
from vangogh.common.logging import get_logger
from vangogh.common.models import AdminUser, RolePackOperator

log = get_logger("lark_card_consumer")

_MAIN_LOOP: asyncio.AbstractEventLoop | None = None
_HANDLE_TIMEOUT_SEC = 2.5  # 飞书回调 3 秒死线，留余量
_RESTART_BACKOFF_SEC = 10
# 主动回收长连接周期：飞书 WS 长连接空闲数小时后会进入「ping 仍通、但事件不再投递」
# 的半死态（实测），定期强制重连让连接在用户点击前始终新鲜。取值须远小于僵死阈值。
_WS_RECYCLE_SEC = 600

def _toast(toast_type: str, content: str, card: dict | None = None) -> dict[str, Any]:
    resp: dict[str, Any] = {"toast": {"type": toast_type, "content": content}}
    if card is not None:
        resp["card"] = {"type": "raw", "data": card}
    return resp


def maybe_start(main_loop: asyncio.AbstractEventLoop) -> None:
    """按配置启动 WS 消费线程；推送未启用或凭据缺失时跳过（不 crash）。"""
    if not lark_notify.push_ready():
        return
    start_in_thread(main_loop)


def start_in_thread(main_loop: asyncio.AbstractEventLoop) -> None:
    global _MAIN_LOOP
    _MAIN_LOOP = main_loop
    threading.Thread(target=_run_forever, daemon=True, name="lark-ws").start()
    log.info("lark_card_consumer_started")


def _run_forever() -> None:
    # 子线程无默认 event loop（py3.11+ 直接抛错），SDK start() 前必须显式设置
    asyncio.set_event_loop(asyncio.new_event_loop())
    while True:
        try:
            _run_ws_client()  # 阻塞；SDK 自带断线重连
        except Exception:  # noqa: BLE001
            log.exception("lark_ws_crashed")
        time.sleep(_RESTART_BACKOFF_SEC)


def _run_ws_client() -> None:
    import lark_oapi as lark
    from lark_oapi.ws import client as ws_mod

    cfg = get_config().lark
    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_card_action_trigger(_on_card_action)
        .build()
    )
    client = lark.ws.Client(
        cfg.app_id,
        cfg.app_secret,
        event_handler=handler,
        log_level=lark.LogLevel.INFO,
        domain=cfg.host,
    )
    _spawn_recycle_watchdog(client, ws_mod)
    client.start()  # 阻塞；SDK 自带 auto_reconnect


def _spawn_recycle_watchdog(client: Any, ws_mod: Any) -> None:
    """守护线程：每 _WS_RECYCLE_SEC 强制断开一次，借 SDK 的 auto_reconnect 换新连接。

    规避飞书 WS 长连接「空闲僵死」：连接空闲数小时后，运营点击卡片的首个事件帧会被
    静默丢弃（approve 不执行、卡片与后台都不更新），第二次点击才恢复；期间无重连日志、
    ping 每 90s 仍成功。主动定期重连使连接始终新鲜。断开瞬间极小窗口内到达的事件可能
    丢失，但远优于连接老化后的持续失效（且飞书 WS 为 at-least-once，多会重投）。
    """

    def _loop() -> None:
        while True:
            time.sleep(_WS_RECYCLE_SEC)
            _force_reconnect(client, getattr(ws_mod, "loop", None))

    threading.Thread(target=_loop, daemon=True, name="lark-ws-recycle").start()


def _force_reconnect(client: Any, sdk_loop: Any) -> None:
    """在 SDK 事件循环上强制断开当前连接；SDK 的 auto_reconnect 随即重建新连接。

    reach 进 SDK 私有面（`_conn` / `_disconnect()` / 模块级 `loop`）是有意为之：
    lark-oapi(1.7.0) 无公开的「主动重连」接口——`auto_reconnect` 只在读帧失败时被动触发，
    `on_reconnecting/on_reconnected` 只是反应式回调，都无法主动重置一条「ping 通但已僵死」
    的空闲连接。`_disconnect()` 是唯一手段。升级 lark-oapi 时需复核这些私有符号是否仍在。
    """
    if sdk_loop is None or getattr(client, "_conn", None) is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(client._disconnect(), sdk_loop)
        log.info("lark_ws_recycled")
    except Exception:  # noqa: BLE001
        log.exception("lark_ws_recycle_failed")


def _on_card_action(data: Any) -> Any:
    """SDK 回调入口（WS 线程内）。取 operator open_id、按钮 value 与表单值，调回主 loop。"""
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        P2CardActionTriggerResponse,
    )

    event = getattr(data, "event", None)
    operator = getattr(event, "operator", None)
    action = getattr(event, "action", None)
    open_id = getattr(operator, "open_id", None)
    value = getattr(action, "value", None) or {}
    form_value = getattr(action, "form_value", None) or {}
    return P2CardActionTriggerResponse(_dispatch(open_id, value, form_value))


def _dispatch(
    open_id: str | None,
    value: dict[str, Any],
    form_value: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """WS 线程侧：把异步处理调度回主 loop，同步等待并兜底超时。"""
    if _MAIN_LOOP is None or _MAIN_LOOP.is_closed():
        return _toast("error", "服务未就绪，请到后台处理")
    fut = asyncio.run_coroutine_threadsafe(
        _handle_action(open_id, value, form_value), _MAIN_LOOP
    )
    try:
        return fut.result(timeout=_HANDLE_TIMEOUT_SEC)
    except Exception:  # noqa: BLE001
        fut.cancel()
        log.exception("lark_card_action_failed", open_id=open_id, value=value)
        return _toast("error", "处理超时，请到后台重试")


async def _handle_action(
    open_id: str | None,
    value: dict[str, Any],
    form_value: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """主 loop 内执行：鉴权 → 审批（整批或逐条）→ 返回 toast + 已处理态卡片。"""
    action = value.get("action")
    try:
        feedback_id = int(value.get("feedback_id"))  # 客户端可能把 value 数字回传成字符串
    except (TypeError, ValueError):
        return _toast("error", "无法识别的操作，请到后台处理")
    if action not in ("accept", "reject", "resolve"):
        return _toast("error", "无法识别的操作，请到后台处理")
    if not open_id:
        return _toast("error", "未取得操作人身份，请到后台处理")

    decisions: list[dict[str, Any]] | None = None
    if action == "resolve":
        decisions = parse_resolve_form_value(form_value)
        if decisions is None:
            return _toast("error", "未取得勾选结果，请到后台处理")

    # 关键可观测性：每个到达 handler 的卡片动作都记一条。若某次点击后台无此日志，
    # 即证明事件帧根本没到达（例如长连接僵死丢帧），而非鉴权/审批失败。
    log.info(
        "lark_card_action_received",
        open_id=open_id,
        action=action,
        feedback_id=feedback_id,
    )

    from vangogh.common.db import get_session_factory

    async with get_session_factory()() as session:
        user = (
            await session.execute(
                select(AdminUser).where(AdminUser.lark_open_id == open_id)
            )
        ).scalar_one_or_none()
        if user is None or user.status != "active":
            log.info("lark_card_action_denied", reason="no_account", open_id=open_id)
            return _toast("error", "你没有可用的后台账号，无法审批")

        is_super = bool(user.is_super) or open_id in get_config().lark.super_open_ids
        scope_role_pack_id: int | None = None
        if not is_super:
            perms = await aggregate_permissions(session, user)
            if "feedback.write" not in perms:
                log.info("lark_card_action_denied", reason="no_perm", open_id=open_id)
                return _toast("error", "无审批权限，请到后台查看")
            scope_role_pack_id = (
                await session.execute(
                    select(RolePackOperator.role_pack_id).where(
                        RolePackOperator.admin_user_id == user.id
                    )
                )
            ).scalar_one_or_none()

        kwargs: dict[str, Any] = dict(
            actor=user.username,
            reason=None,
            scope_role_pack_id=scope_role_pack_id,
            channel="lark_card",
        )
        try:
            outcome = await (
                feedback_approval_svc.resolve(session, feedback_id, decisions, **kwargs)
                if decisions is not None
                else feedback_approval_svc.approve(
                    session, feedback_id, action=action, **kwargs
                )
            )
        except VangoghError as exc:
            if exc.code == "FEEDBACK_NOT_FOUND":
                return _toast("error", "反馈不存在或不在你的审批范围内")
            log.warning("lark_card_approve_failed", code=exc.code, feedback_id=feedback_id)
            return _toast("error", f"处理失败：{exc.message}")

        card = await feedback_approval_svc.build_status_card(
            session, outcome.feedback, "lark_card"
        )
        log.info(
            "lark_card_action_done",
            action=action,
            feedback_id=feedback_id,
            actor=user.username,
            already_processed=outcome.already_processed,
        )
        if outcome.already_processed:
            return _toast(
                "info", f"已被 {outcome.feedback.assignee or '他人'} 处理", card
            )
        # 整批与逐条共用同一出口：部分采纳报 x/y，其余按终态报「采纳/忽略」
        # （reject 的用户语义是「忽略」，内部标识不变，见 lark_card 模块注释）
        accepted, total = feedback_approval_svc.decision_counts(outcome.feedback)
        if 0 < accepted < total:
            return _toast("success", f"已采纳 {accepted}/{total} 条", card)
        label = "采纳" if outcome.feedback.status == "accepted" else "忽略"
        return _toast("success", f"已{label}反馈 #{feedback_id}", card)
