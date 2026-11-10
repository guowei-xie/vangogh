"""把落在各处的 username 解析成可读姓名。

为什么需要这层：飞书首登自动建号时，若飞书没返回邮箱，用户名会回落成
`lark_<open_id 尾 12 位>`（admin_user_svc._derive_unique_username），运营看不出是谁；
而真名一直存在同一行的 display_name 上，只是从没被 join 出来。

口径：
- 只做展示层解析，**存储值一律不动**。工作台的「我最近处理过的」用
  `reviewer === session.username` 做等值筛选，改存储会让它静默失效。
- 解析不中就回落原值：MCP 客户端自报的 agent 标签、token 标签、历史脏值
  本来就不是后台账号，join 不中是常态，不是异常。
- 不按 status 过滤：已停用账号的历史提案同样要显示姓名。
"""
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.models import AdminUser

#: 没记录操作人的历史行的占位。审计里的 details.actor 是后加的字段，
#: 早期的运营动作行（change_proposal.apply 等）压根没写过它。
UNRECORDED = "(未记录)"


async def resolve_display_names(
    session: AsyncSession, usernames: Iterable[str | None]
) -> dict[str, str]:
    """username -> display_name。查不到的 key 不出现在结果里，由调用方回落原值。"""
    codes = {u for u in usernames if u}
    if not codes:
        return {}
    rows = (
        await session.execute(
            select(AdminUser.username, AdminUser.display_name).where(
                AdminUser.username.in_(codes)
            )
        )
    ).all()
    return {r.username: r.display_name for r in rows if r.display_name}


def label(username: str | None, names: dict[str, str]) -> str | None:
    """展示用姓名；没有账号或解析不中时原样回落。"""
    if not username:
        return username
    return names.get(username) or username
