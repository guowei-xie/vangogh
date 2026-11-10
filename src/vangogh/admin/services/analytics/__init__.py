"""运营分析聚合，按**视角**（lens）组织。

旧版是一个 946 行的 ``analytics_svc.py``，五个聚合函数各带一个 ``source`` 字符串
参数。问题不在长度，在于「来源」被当成了横切筛选器：client / data_app / admin
其实是三种不同的业务对象，各有各的实体、维度和指标语义，硬塞进一套 Tab 结构
之后，笛卡尔积里大半格子无意义——切到「数据应用」，角色包 Tab 必然全空，
「活跃用户」变成「活跃 API Key」却顶着原来的标题。

现在每个视角是一个类型（见 :mod:`scopes`）：它自己知道自己筛哪一类行，也自己
声明能接受哪些筛选。"某个板块吃哪些筛选"因此成为结构性事实，而不是靠人记得
在路由和 service 两处同时写对。

模块划分：

- :mod:`window` / :mod:`metrics` —— 纯函数，不碰 DB，可脱离数据库测试
- :mod:`scopes` —— 四个视角类型 + 它们的筛选契约
- :mod:`client_lens` —— 分析师客户端（实体是「人」）
- :mod:`data_app_lens` —— 对外数据应用（实体是「应用 / API Key」）
- :mod:`consumption` —— 表热度 / 模板用量 / 错误码，两个 lens 共用实现
- :mod:`flywheel` —— 内容飞轮，不读审计表
- :mod:`ops_lens` —— 后台运营动作，归审计中心
- :mod:`notes` —— 口径提示，由后端下发，前端不抄第二份
"""
from __future__ import annotations

from . import client_lens, consumption, data_app_lens, flywheel, notes, ops_lens
from .scopes import (
    ANALYTICS_FILTER_KEYS,
    LENSES,
    ClientScope,
    DataAppScope,
    FlywheelScope,
    OpsScope,
)
from .window import (
    DEFAULT_WINDOW_DAYS,
    MAX_WINDOW_DAYS,
    Granularity,
    parse_window,
)

__all__ = [
    "ANALYTICS_FILTER_KEYS",
    "DEFAULT_WINDOW_DAYS",
    "LENSES",
    "MAX_WINDOW_DAYS",
    "ClientScope",
    "DataAppScope",
    "FlywheelScope",
    "Granularity",
    "OpsScope",
    "client_lens",
    "consumption",
    "data_app_lens",
    "flywheel",
    "notes",
    "ops_lens",
    "parse_window",
]
