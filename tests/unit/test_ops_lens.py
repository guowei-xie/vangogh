"""运营动作视角。

它从分析看板搬到了审计中心。搬家的理由是结构性的，测试也就守着这几条：
plugin_build 的次数不表达资源消耗、实体是运营账号、权限该跟审计走而不是分析。
"""
from __future__ import annotations

from datetime import datetime

from vangogh.admin.services.analytics import OpsScope
from vangogh.admin.services.analytics.scopes import DRY_RUN_TOOL
from vangogh.common.audit_source import CallSource

_T0 = datetime(2026, 8, 1)
_T1 = datetime(2026, 8, 31)


def test_ops_scope_pins_admin_source():
    assert OpsScope.SOURCE is CallSource.ADMIN


def test_ops_summary_route_uses_audit_read_not_analytics_read():
    """只做反馈的运营不该因为想看自己的操作记录而被要求分析权限。"""
    import inspect

    from vangogh.admin.routes import audit as mod

    src = inspect.getsource(mod.audit_summary)
    # 只看权限绑定本身：docstring 里会提到 analytics.read（在解释为什么不用它）
    assert 'require_perm("analytics.read")' not in src
    assert "_AUDIT_READ" in src


def test_ops_lens_is_not_exposed_as_a_dashboard_lens():
    """看板的筛选契约里不该再出现运营动作——它已经不是一个分析视角。"""
    from vangogh.admin.routes.analytics import router

    paths = {r.path for r in router.routes}  # type: ignore[attr-defined]
    assert not any("ops" in p or "admin" in p for p in paths)


def test_dry_run_is_excluded_from_data_app_lens_by_default():
    """后台试跑带 data_app_id，但它是运营点的，不是对接方真实调用。"""
    from vangogh.admin.services.analytics import DataAppScope

    from sqlalchemy import and_
    from sqlalchemy.dialects import mysql

    def sql(scope: DataAppScope) -> str:
        return str(
            and_(*scope.conds()).compile(
                dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )

    default = DataAppScope(start=_T0, end=_T1, granularity="day")
    assert DRY_RUN_TOOL in sql(default)
    # 显式要看试跑时才放进来
    included = DataAppScope(
        start=_T0, end=_T1, granularity="day", include_dry_run=True
    )
    assert DRY_RUN_TOOL not in sql(included)


def test_pulse_is_the_only_cross_source_aggregate():
    """跨来源只合计「调用次数」——那个词跨来源同义。

    「活跃」类指标不合并：把人、API Key、运营点击加在一起得到的数不表达任何东西，
    旧版的 source=all 干的正是这件事。
    """
    import inspect

    from vangogh.admin.services.analytics import ops_lens

    src = inspect.getsource(ops_lens.pulse)
    assert "active" not in src.split('"""')[2], "pulse 不该产出任何「活跃」类指标"
