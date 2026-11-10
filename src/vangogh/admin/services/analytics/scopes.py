"""视角（lens）与它能接受的筛选。

这是整次重构的结构核心。旧代码把「来源」做成一个横切参数 ``source: Source``，
五个聚合函数各自决定收不收 role_code、收不收 source，于是出现了三类静默错误：

- ``/analytics/users`` 的签名里根本没有 source，service 内部硬写 "client"，
  前端切来源数字一个不变；
- ``/analytics/roles`` 不收 role_code，选了角色包仍画全部 lane；
- ``/analytics/content`` 收下 granularity 却不用。

三类都不报错，只是不生效——因为 FastAPI 默认忽略未声明的 query 参数，而 service
签名与路由签名之间没有任何强制关系。

现在每个视角是一个类型：它自己知道自己筛哪一类行（``conds()`` 内部硬编码
``sa_conds``，不再由字符串参数指定），也自己声明能接受哪些筛选（``ACCEPTS``）。
"某个板块吃哪些筛选"因此从注释变成了可断言的结构。
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import and_
from sqlalchemy.dialects import mysql

from vangogh.common.audit_source import CallSource, sa_conds
from vangogh.common.models import AuditLog

from .window import Granularity

#: 顶部筛选条可能出现的全部 query 参数，即「越界参数硬拒」的判定域——不在这张表里
#: 的参数（分页、缓存串等）不参与判定，免得把无关参数也拒了。
#:
#: 从 LENSES 派生而不是手写：手写的那份漏登记一个键，守卫就会**静默放行**它，
#: 而静默放行正是这次重构要消灭的失效模式。``source`` 单独列出——它已经不是任何
#: 视角的筛选（升格成视角本身了），但旧链接还会传，必须继续被拒。
_RETIRED_KEYS: frozenset[str] = frozenset({"source"})

#: 后台试跑的 tool 名。它带 data_app_id，因此天然落在 DATA_APP 桶里，
#: 但它是运营在后台点的，不是对接方真实调用。
DRY_RUN_TOOL = "admin.data_app.dry_run"


@dataclass(frozen=True)
class _WindowScope:
    """所有视角共有的部分：时间窗 + 粒度 + 筛选契约。

    刻意不含「来源」——飞轮读的是 feedback / materials / proposals 三张表，
    「审计行的来源」对它没有意义。它曾经继承一个以 SOURCE 为核心的基类，代价是
    要用 ``SOURCE = None  # type: ignore`` 和一个抛 NotImplementedError 的
    ``conds()`` 两根钉子把自己钉住，而 meta 路由只能靠 ``if cls.SOURCE`` 的真值
    判断来表达"这个视角不查审计表"。
    """

    start: datetime
    end: datetime
    granularity: Granularity

    #: 本视角接受的 query 参数名。子类补充自己的维度。
    ACCEPTS: ClassVar[frozenset[str]] = frozenset({"from", "to", "granularity"})


@dataclass(frozen=True)
class _AuditScope(_WindowScope):
    """查审计表的视角：多一个「来源」维度，以及由它派生的 WHERE。"""

    #: 本视角筛哪一类审计行。
    SOURCE: ClassVar[CallSource] = CallSource.ALL

    def conds(self) -> list[Any]:
        """本视角的基础 WHERE 条件：时间窗 + 来源。"""
        return [AuditLog.ts >= self.start, AuditLog.ts < self.end] + sa_conds(self.SOURCE)

    def where_sql(self) -> tuple[str, dict[str, Any]]:
        """本视角的 WHERE 片段 + 绑定参数，给必须走裸 SQL 的查询用。

        为什么不复用 ``audit_source.sql_clause``：那一份只投影「来源」一个维度，
        于是 ``_table_hotness`` 曾经漏掉了 ``app_id`` 收窄与 dry_run 排除——
        按单个应用筛选时，表热度面板照样列出所有应用的表。视角知道的条件必须
        整条给出去，不能由调用方挑着拼。

        保留绑定参数而不是 ``literal_binds``：``role_code`` / ``app_code`` 是用户
        输入，不该被内联进 SQL 字符串。
        """
        compiled = and_(*self.conds()).compile(dialect=mysql.dialect(paramstyle="named"))
        return str(compiled), dict(compiled.params)

@dataclass(frozen=True)
class ClientScope(_AuditScope):
    """分析师客户端视角：实体是「人」（token）。"""

    role_code: str | None = None

    ACCEPTS: ClassVar[frozenset[str]] = frozenset(
        {"from", "to", "granularity", "role_code"}
    )
    SOURCE: ClassVar[CallSource] = CallSource.CLIENT

    def conds(self) -> list[Any]:
        conds = super().conds()
        if self.role_code:
            conds.append(AuditLog.role_code == self.role_code)
        return conds


@dataclass(frozen=True)
class DataAppScope(_AuditScope):
    """对外数据应用视角：实体是「应用 / API Key」，没有"人"的概念。

    刻意不接 role_code：对外链路写进 role_code 列的是 ``app:<code>``，与"应用"
    是同一维度的两种写法。再摆一个角色包下拉纯属误导——那正是运营看到
    "切到数据应用后角色包 Tab 全空"的由来。
    """

    app_id: int | None = None
    app_code: str | None = None
    #: 后台试跑（admin.data_app.dry_run）默认不算真实对外调用。
    include_dry_run: bool = False

    ACCEPTS: ClassVar[frozenset[str]] = frozenset(
        {"from", "to", "granularity", "app_code"}
    )
    SOURCE: ClassVar[CallSource] = CallSource.DATA_APP

    def conds(self) -> list[Any]:
        conds = super().conds()
        if self.app_id is not None:
            conds.append(AuditLog.data_app_id == self.app_id)
        if not self.include_dry_run:
            conds.append(AuditLog.tool != DRY_RUN_TOOL)
        return conds


@dataclass(frozen=True)
class OpsScope(_AuditScope):
    """后台运营动作视角。归审计中心（/audit/summary），不在分析看板里。

    它没有"用量"语义：plugin_build 的次数不表达任何资源消耗，实体是运营账号
    而非被服务的对象。
    """

    actor: str | None = None

    ACCEPTS: ClassVar[frozenset[str]] = frozenset(
        {"from", "to", "granularity", "actor"}
    )
    SOURCE: ClassVar[CallSource] = CallSource.ADMIN

    def conds(self) -> list[Any]:
        conds = super().conds()
        if self.actor:
            conds.append(AuditLog.details["actor"].as_string() == self.actor)
        return conds


@dataclass(frozen=True)
class FlywheelScope(_WindowScope):
    """内容与飞轮效能：读 feedback / materials / proposals，不读审计表。

    它继承 :class:`_WindowScope` 而不是 :class:`_AuditScope`——「来源」这个维度
    对它不存在，于是它连 ``conds()`` 都没有，误用是**类型错误**而不是运行时
    异常。旧版把它和吃 source 的板块摆在同一屏、共用一个筛选条，运营自然会以为
    飞轮数字也被筛过了。
    """


#: lens key -> Scope 类型。/analytics/meta 与路由依赖工厂都从这里取，
#: 保证「前端看到的筛选控件」与「后端真正接受的参数」同源。
LENSES: dict[str, type[_WindowScope]] = {
    "client": ClientScope,
    "data_app": DataAppScope,
    "flywheel": FlywheelScope,
    "ops": OpsScope,
}


ANALYTICS_FILTER_KEYS: frozenset[str] = _RETIRED_KEYS.union(
    *(cls.ACCEPTS for cls in LENSES.values())
)


def scope_fields(scope_cls: type[_WindowScope]) -> list[str]:
    """dataclass 字段名，用于契约自检（ACCEPTS 不该声明字段里没有的维度）。"""
    return [f.name for f in fields(scope_cls)]
