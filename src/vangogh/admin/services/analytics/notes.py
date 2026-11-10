"""口径提示：由后端下发，前端不抄第二份。

埋点何时生效是后端的事实。此前它是前端的一个常量（``DashboardPage.vue`` 的
COVERAGE_HINT），于是第二次埋点扩容（对外元数据接口）发生时，没有任何机制提醒
前端更新那句话。
"""
from __future__ import annotations

from typing import Any, Literal, TypedDict

from vangogh.common.config import get_config

Level = Literal["info", "warn"]


class Note(TypedDict):
    level: Level
    text: str


CLIENT_COVERAGE: Note = {
    "level": "info",
    "text": (
        "全工具埋点由 [audit] log_all_tools 控制；开启前的历史数据仅包含取数与"
        "反馈上报调用，跨开启时点看趋势会有一次台阶。"
    ),
}

FIXED_WINDOW_RETENTION: Note = {
    "level": "info",
    "text": "周留存固定看最近 4 周，不随上方所选时间窗变化。",
}

FIXED_WINDOW_IDLE: Note = {
    "level": "info",
    "text": "闲置凭据固定看 30 天无调用的在用 token，与上方所选时间窗无关。",
}

UNATTRIBUTED_CALLS: Note = {
    "level": "info",
    "text": (
        "会话启动类的元数据调用不带角色上下文，因此角色维度的合计天然小于总调用量；"
        "差额见概览的「无角色上下文调用」。"
    ),
}

FLYWHEEL_WINDOW: Note = {
    "level": "info",
    "text": (
        "各环节按自身创建时间统计，不是同一批反馈的 cohort；窗口末尾提交的反馈"
        "还来不及走完流程，转化率天然偏低——看趋势不看绝对值。"
    ),
}

DATA_APP_NO_PERSON: Note = {
    "level": "warn",
    "text": (
        "对外应用没有「人」的粒度：审计里记的是 API Key，同一把 Key 背后可能是"
        "定时任务也可能是多个消费方。需要人级归因请让对接方按用途拆 Key。"
    ),
}

DATA_APP_META_STEP: Note = {
    "level": "warn",
    "text": (
        "元数据接口（/me /tables /templates）的埋点晚于取数接口，「元数据调用」"
        "一列在启用日之前恒为 0。主口径请看「取数调用」。"
    ),
}


def client_notes() -> list[Note]:
    return [CLIENT_COVERAGE, UNATTRIBUTED_CALLS]


def data_app_notes() -> list[Note]:
    """元数据台阶那条提示只在埋点还没开时给。

    开关的真源是配置项，不在这里抄第二份——本模块的立论正是「埋点何时生效是
    后端的事实，抄一份就会漏更新」，抄的人不该是它自己。此前这里硬编码了一个
    常量，部署方打开开关后这条 warn 会永久挂在页面顶部。
    """
    notes = [DATA_APP_NO_PERSON]
    if not get_config().audit.log_external_meta:
        notes.append(DATA_APP_META_STEP)
    return notes


def flywheel_notes() -> list[Note]:
    return [FLYWHEEL_WINDOW]


def as_meta(*, notes: list[Note], has_data: dict[str, bool]) -> dict[str, Any]:
    """统一的响应 meta。

    ``has_data`` 让前端能把「窗口内无数据」与「补零后的一条全零线」分开——那是
    只有后端知道的事实（判定发生在 ``fill_buckets`` 之前）。

    曾经还有一个 ``filters_applied``，想让板块头如实标注"这块吃了哪些筛选"。它
    从未被任何前端消费——板块头的口径标注实际是各 PanelCard 的 ``fixed-note``
    字符串。既然界面没有用它的地方，就不该为它维护一份 ``getattr`` 兼容逻辑。
    """
    return {"notes": notes, "has_data": has_data}
