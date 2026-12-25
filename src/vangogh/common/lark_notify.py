"""新反馈飞书通知卡片推送编排（gateway 进程在 submit_feedback commit 后调用）。

设计点：
- **不复用请求 session**：提报响应必须先稳定下发；推送用独立短 session，
  任何失败被 try/except 吞掉只记日志，绝不影响 submit_feedback 主路径。
- 接收人解析：角色包绑定运营（active 且有 lark_open_id）优先；不满足回落
  cfg.lark_notify.fallback_open_ids；两者皆空则静默不发。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common import bg_tasks, lark_client
from vangogh.common.config import get_config
from vangogh.common.lark_card import build_feedback_card
from vangogh.common.logging import get_logger
from vangogh.common.models import (
    AdminUser,
    Feedback,
    FeedbackLarkMessage,
    RolePack,
    RolePackOperator,
)

log = get_logger("lark_notify")


def push_ready() -> bool:
    """推送/回调链路是否可用的唯一判定：lark_notify.enabled 且 [lark] 凭据齐全。

    gateway 推送与 admin 卡片状态同步共用。enabled=true 但凭据
    缺失属于配置错误，记 warning 后按未启用处理（旁路能力不 crash 主链路）。
    """
    cfg = get_config()
    if not cfg.lark_notify.enabled:
        return False
    if not (cfg.lark.app_id and cfg.lark.app_secret):
        log.warning(
            "lark_notify_misconfigured",
            reason="lark_notify.enabled=true 但 [lark] app_id/app_secret 缺失",
        )
        return False
    return True


def feedback_detail_url(feedback_id: int) -> str:
    base = get_config().lark_notify.admin_base_url.rstrip("/")
    return f"{base}/admin/feedback/{feedback_id}"


async def resolve_recipients(session: AsyncSession, role_pack_id: int | None) -> list[str]:
    """返回应接收推送的飞书 open_id 列表（去重、保序）。"""
    if role_pack_id is not None:
        operator = (
            await session.execute(
                select(AdminUser)
                .join(RolePackOperator, RolePackOperator.admin_user_id == AdminUser.id)
                .where(RolePackOperator.role_pack_id == role_pack_id)
            )
        ).scalar_one_or_none()
        if operator is not None and operator.status == "active" and operator.lark_open_id:
            return [operator.lark_open_id]
    return list(dict.fromkeys(get_config().lark_notify.fallback_open_ids))


async def notify_new_feedback(feedback_id: int) -> None:
    """向绑定运营/兜底接收人推送新反馈通知卡片，并登记 message_id（供后续状态 PATCH）。

    任何异常都被吞掉（只记日志）；单个接收人失败不影响其余接收人。
    """
    try:
        from vangogh.common.db import get_session_factory

        async with get_session_factory()() as session:
            feedback = (
                await session.execute(select(Feedback).where(Feedback.id == feedback_id))
            ).scalar_one_or_none()
            if feedback is None or feedback.status != "new":
                return
            recipients = await resolve_recipients(session, feedback.role_pack_id)
            if not recipients:
                log.info("lark_notify_no_recipient", feedback_id=feedback_id)
                return
            role_pack_name = None
            if feedback.role_pack_id:
                role_pack_name = (
                    await session.execute(
                        select(RolePack.name).where(RolePack.id == feedback.role_pack_id)
                    )
                ).scalar_one_or_none()
            card = build_feedback_card(
                feedback=feedback,
                role_pack_name=role_pack_name,
                detail_url=feedback_detail_url(feedback.id),
                state="pending",
            )
            sent = 0
            for open_id in recipients:
                try:
                    message_id = await lark_client.send_card(open_id, card)
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "lark_notify_send_failed",
                        feedback_id=feedback_id,
                        receiver=open_id,
                        error=str(exc),
                    )
                    continue
                session.add(
                    FeedbackLarkMessage(
                        feedback_id=feedback.id,
                        message_id=message_id,
                        receiver_open_id=open_id,
                    )
                )
                sent += 1
            if sent:
                await session.commit()
            log.info(
                "lark_notify_sent",
                feedback_id=feedback_id,
                recipients=len(recipients),
                sent=sent,
            )
    except Exception:  # noqa: BLE001
        log.exception("lark_notify_failed", feedback_id=feedback_id)


def schedule_notify(feedback_id: int) -> None:
    """fire-and-forget 调度推送；未启用（或凭据缺失）时直接跳过。"""
    if not push_ready():
        return
    bg_tasks.spawn(notify_new_feedback(feedback_id))
