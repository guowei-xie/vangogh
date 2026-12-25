"""内容与飞轮效能：反馈 → 素材 → 提案 → 合入。

**不读 audit_log**，因此调用来源与角色包筛选对它毫无意义。旧版把它和吃 source
的板块摆在同一屏、共用一个筛选条，运营自然会以为飞轮数字也被筛过了——现在它
独占一页，筛选条上只有时间窗。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.models import ChangeProposal, Feedback, FeedbackMaterial
from vangogh.common.timebase import db_to_utc, db_utc_offset_seconds

from .metrics import _rate, _round1
from .scopes import FlywheelScope


async def feedback_funnel(
    session: AsyncSession, scope: FlywheelScope
) -> dict[str, Any]:
    """反馈 → 素材 → 提案 → 合入 的转化与处理时长。

    各级都按**自身创建时间**落在窗口内统计，所以这是"同期产出"而非严格 cohort：
    窗口末尾提交的反馈还来不及合入，转化率天然偏低，属预期。
    """
    feedback_total, feedback_accepted = (
        await session.execute(
            select(
                func.count(),
                func.sum(case((Feedback.status == "accepted", 1), else_=0)),
            ).where(Feedback.created_at >= scope.start, Feedback.created_at < scope.end)
        )
    ).one()
    materials = (
        await session.execute(
            select(func.count()).where(
                FeedbackMaterial.created_at >= scope.start,
                FeedbackMaterial.created_at < scope.end,
            )
        )
    ).scalar_one()
    proposals, merged, rejected = (
        await session.execute(
            select(
                func.count(),
                func.sum(case((ChangeProposal.status == "merged", 1), else_=0)),
                func.sum(case((ChangeProposal.status == "rejected", 1), else_=0)),
            ).where(
                ChangeProposal.created_at >= scope.start, ChangeProposal.created_at < scope.end
            )
        )
    ).one()

    # 提案从建单到合入的平均小时数（只看窗口内已合入的）
    # merged_at 是 naive UTC，created_at 是 DB 时钟：先折到同一基准再相减
    merged_at_db = func.timestampadd(
        text("SECOND"), db_utc_offset_seconds(), ChangeProposal.merged_at
    )
    avg_merge_hours = (
        await session.execute(
            select(
                func.avg(
                    func.timestampdiff(
                        text("HOUR"), ChangeProposal.created_at, merged_at_db
                    )
                )
            ).where(
                ChangeProposal.merged_at.isnot(None),
                ChangeProposal.merged_at >= db_to_utc(scope.start),
                ChangeProposal.merged_at < db_to_utc(scope.end),
            )
        )
    ).scalar_one()

    feedback_total = int(feedback_total or 0)
    feedback_accepted = int(feedback_accepted or 0)
    proposals = int(proposals or 0)
    merged = int(merged or 0)
    return {
        "stages": [
            {"stage": "反馈提交", "count": feedback_total},
            {"stage": "反馈采纳", "count": feedback_accepted},
            {"stage": "沉淀素材", "count": int(materials or 0)},
            {"stage": "发起提案", "count": proposals},
            {"stage": "合入资产", "count": merged},
        ],
        # 单独给一份 merged：前端别去 stages 里按中文标签反查，那等于把 UI 文案
        # 变成隐式契约，改个字就静默变 0
        "merged": merged,
        "rejected_proposals": int(rejected or 0),
        "accept_rate": _rate(feedback_accepted, feedback_total),
        "merge_rate": _rate(merged, proposals),
        "avg_merge_hours": _round1(avg_merge_hours),
    }
