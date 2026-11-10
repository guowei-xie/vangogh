"""视角契约自检。

守的是「前端摆了个控件、后端不认」这类静默失效——那正是本次重构的起因：
users 端点不收 source、roles 端点不收 role_code，前端照传，UI 上毫无提示。
"""
from __future__ import annotations

from datetime import datetime

import pytest

from vangogh.admin.services.analytics.scopes import (
    ANALYTICS_FILTER_KEYS,
    DRY_RUN_TOOL,
    LENSES,
    ClientScope,
    DataAppScope,
    scope_fields,
)
from vangogh.common.audit_source import CallSource

_T0 = datetime(2026, 8, 1)
_T1 = datetime(2026, 8, 31)

# query 参数名 -> dataclass 字段名。from/to 是 SQL 关键字与 Python 关键字，
# 落到字段上分别是 start/end。
_PARAM_TO_FIELD = {
    "from": "start",
    "to": "end",
    "granularity": "granularity",
    "role_code": "role_code",
    "app_code": "app_code",
    "actor": "actor",
}


@pytest.mark.parametrize("key,cls", sorted(LENSES.items()))
def test_accepts_only_declares_dimensions_that_exist(key, cls):
    """ACCEPTS 里的每个参数都必须有对应字段，否则就是声明了一个收不下的筛选。"""
    names = set(scope_fields(cls))
    for param in cls.ACCEPTS:
        field = _PARAM_TO_FIELD[param]
        assert field in names, f"{key} 声明接受 {param}，但 {cls.__name__} 没有 {field} 字段"


def test_retired_source_param_is_still_in_the_judgment_domain():
    """``source`` 已不是任何视角的筛选，但必须继续被守卫拒掉。

    判定域现在从 LENSES 派生（手写的全集漏一个键就会让守卫**静默放行**它），
    因此 "ACCEPTS ⊆ 全集" 恒真、不必再断言。真正要守的是反面：已退役的旧参数
    不能因为不在任何 ACCEPTS 里就掉出判定域——旧链接还会传它。
    """
    assert "source" in ANALYTICS_FILTER_KEYS
    assert all("source" not in cls.ACCEPTS for cls in LENSES.values())


def test_no_lens_accepts_source():
    """source 不再是筛选参数——它已经升格成视角本身。

    留着它就等于留着「一个筛选条服务多种业务对象」的老毛病。
    """
    for key, cls in LENSES.items():
        assert "source" not in cls.ACCEPTS, f"{key} 不该再接受 source 参数"


def test_data_app_lens_does_not_accept_role_code():
    """对外应用不走角色包授权，摆一个角色下拉只会误导。"""
    assert "role_code" not in DataAppScope.ACCEPTS


def test_client_lens_does_not_accept_app_code():
    assert "app_code" not in ClientScope.ACCEPTS


def test_each_lens_pins_its_own_source():
    """来源由类型给死，不再由字符串参数指定——这是硬编码错口径不可能发生的前提。"""
    assert LENSES["client"].SOURCE is CallSource.CLIENT
    assert LENSES["data_app"].SOURCE is CallSource.DATA_APP
    assert LENSES["ops"].SOURCE is CallSource.ADMIN


# --------------------------- 条件注入（取代旧的 _base_conds 测试） ---------------------------


def test_client_scope_appends_role_filter_only_when_given():
    """旧 _base_conds 的行为搬到这里：给了 role_code 才多一个条件。"""
    base = ClientScope(start=_T0, end=_T1, granularity="day")
    assert len(base.conds()) == len(
        ClientScope(start=_T0, end=_T1, granularity="day", role_code=None).conds()
    )
    with_role = ClientScope(
        start=_T0, end=_T1, granularity="day", role_code="ecom-ops-analyst"
    )
    assert len(with_role.conds()) == len(base.conds()) + 1


def test_data_app_scope_excludes_dry_run_by_default():
    """后台试跑带 data_app_id，但它是运营在后台点的，不是对接方真实调用。"""
    default = DataAppScope(start=_T0, end=_T1, granularity="day")
    included = DataAppScope(
        start=_T0, end=_T1, granularity="day", include_dry_run=True
    )
    assert len(default.conds()) == len(included.conds()) + 1


def test_data_app_scope_narrows_to_one_app_when_given():
    base = DataAppScope(start=_T0, end=_T1, granularity="day")
    one = DataAppScope(start=_T0, end=_T1, granularity="day", app_id=7, app_code="bi")
    assert len(one.conds()) == len(base.conds()) + 1


def test_flywheel_scope_has_no_audit_interface():
    """飞轮不读 audit_log，所以它没有 conds()/SOURCE 可用。

    这是继承层次表达的事实：它继承 _WindowScope（时间窗 + 筛选契约），而不是
    _AuditScope。曾经它继承后者，代价是一个抛 NotImplementedError 的 conds()
    加一个 ``SOURCE = None  # type: ignore``——两根钉子把一个用不上的接口钉在
    身上，误用只能在运行时才炸。
    """
    from vangogh.admin.services.analytics.scopes import (
        FlywheelScope,
        _AuditScope,
        _WindowScope,
    )

    assert issubclass(FlywheelScope, _WindowScope)
    assert not issubclass(FlywheelScope, _AuditScope)
    scope = FlywheelScope(start=_T0, end=_T1, granularity="day")
    assert not hasattr(scope, "conds")





# --------------------------- 裸 SQL 投影 ---------------------------


def test_where_sql_projects_every_dimension_not_just_source():
    """回归：表热度那条裸 SQL 曾经只投影「来源」。

    于是按单个应用筛选时它照样列出所有应用的表、且不排除后台试跑，而同一页的
    概览是筛过的——同屏两个口径，正是这次重构要消灭的那类「货不对版」。
    """
    scope = DataAppScope(
        start=_T0, end=_T1, granularity="day", app_id=7, app_code="bi"
    )
    sql, params = scope.where_sql()
    assert "data_app_id IS NOT NULL" in sql  # 来源
    assert "data_app_id = :data_app_id_1" in sql  # 单应用收窄
    assert "tool != :tool_1" in sql  # 排除后台试跑
    assert params["data_app_id_1"] == 7
    assert params["tool_1"] == DRY_RUN_TOOL


def test_where_sql_keeps_user_input_as_bind_param():
    """role_code / app_code 是用户输入，不能被内联进 SQL 字符串。"""
    evil = "x'; DROP TABLE vangogh_audit_log; --"
    sql, params = ClientScope(
        start=_T0, end=_T1, granularity="day", role_code=evil
    ).where_sql()
    assert evil not in sql
    assert evil in params.values()


# --------------------------- 查询成本的结构性约束 ---------------------------


def test_new_analyst_curve_does_not_reverse_scan_the_audit_table():
    """「新增分析师」必须读 tokens.first_used_at，不得反查 audit_log。

    它曾经是 ``MIN(audit_log.ts) WHERE token_hash IN (窗口内全部活跃 token)``——
    **没有时间下界**，成本随审计表历史无限增长，是唯一一个 ``parse_window`` 的
    180 天守卫管不到的查询；``ix_audit_token_ts`` 的前导列虽然对得上，却因为 WHERE
    里还有 data_app_id 与 tool 两个不在索引里的谓词而无法 index-only。

    换成 tokens 上的一列之后成本与审计表历史无关。这条断言看源码而不是看行为：
    真正要守的是"别再回去反查"，那是个结构事实。
    """
    import inspect

    from vangogh.admin.services.analytics import client_lens

    src = inspect.getsource(client_lens.users_stats)
    assert "Token.first_used_at" in src, "新增曲线应当读 tokens.first_used_at"
    assert "func.min(AuditLog.ts)" not in src, (
        "不要用 MIN(audit_log.ts) 反查首次调用时间——那条查询没有时间下界"
    )
    # 巨型 IN 列表（几千个 64 字符哈希）随之消失
    assert "AuditLog.token_hash.in_(" not in src
    # 选了角色包时新增曲线也要收窄，否则它会算出全平台的数、在筛过的页面上超过
    # 「活跃」。旧实现是靠候选集取自 scope.conds() 顺带做到的，换列之后必须显式写。
    assert "scope.role_code" in src, "新增曲线漏了 role_code 收窄"


def test_every_audit_aggregate_in_the_analytics_package_is_time_bounded():
    """分析包里对 audit_log 的聚合都必须有时间边界。

    ``parse_window`` 的 180 天守卫是这些查询的成本天花板，但它只约束"传进来的窗口
    多宽"，管不到"某条查询压根没用这个窗口"。这条断言扫源码把它补上。

    唯一豁免的是 ``_idle_tokens`` 的兜底：它按 token 取 MAX(ts) 且**不带任何来源
    谓词**，因此在 ``ix_audit_token_ts (token_hash, ts)`` 上是 index-only 的反向
    seek，每个 token O(1)。它的候选集还只有"从没写过 last_used_at 的老 token"，
    随节流写入铺开收敛到空。
    """
    import inspect
    import re

    from vangogh.admin.services.analytics import client_lens, data_app_lens, ops_lens

    exempt = {"_idle_tokens"}
    offenders = []
    for mod in (client_lens, data_app_lens, ops_lens):
        for name, fn in vars(mod).items():
            if not callable(fn) or getattr(fn, "__module__", None) != mod.__name__:
                continue
            if name in exempt:
                continue
            src = inspect.getsource(fn)
            # 只看真正执行查询的函数；纯表达式构造器（如 _query_calls_sum 只返回
            # 一个 SQL 片段）没有"边界"可言。
            if "AuditLog" not in src or "session.execute" not in src:
                continue
            # scope.conds() 自带时间窗；否则必须自己显式写 ts 边界
            bounded = (
                "scope.conds()" in src
                or "conds" in src
                or re.search(r"AuditLog\.ts\s*[<>]", src)
            )
            if not bounded:
                offenders.append(f"{mod.__name__}.{name}")
    assert not offenders, f"这些对 audit_log 的查询没有时间边界：{offenders}"
