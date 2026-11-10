"""视角路由的筛选契约。

这里锁的是本次重构的起因：**前端传了、后端不收，且静默无效**。

FastAPI 默认忽略未声明的 query 参数，所以旧版 `/analytics/users?source=data_app`
既不报错也不生效，页面照常渲染、数字一动不动。三个月没人发现，直到运营说
「切到数据应用后看板货不对版」。

现在越界参数一律 400。下面每条测试都对应一个当年真实存在的静默失效。
"""
from __future__ import annotations

from datetime import datetime

import pytest
from fastapi import Request

from vangogh.admin.routes._analytics_scope import (
    _reject_out_of_scope,
    client_scope,
    data_app_scope,
    flywheel_scope,
    ops_scope,
)
from vangogh.admin.services.analytics import (
    ClientScope,
    DataAppScope,
    FlywheelScope,
    OpsScope,
)
from vangogh.common.errors import VangoghError


def _req(query: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/analytics/x",
            "query_string": query.encode(),
            "headers": [],
        }
    )


# --------------------------- 越界参数硬拒 ---------------------------


@pytest.mark.parametrize(
    "scope_cls,query,offender",
    [
        # 当年 UsersTab 传 source，/analytics/users 签名里根本没有它
        (ClientScope, "source=data_app", "source"),
        # 当年 ContentTab 白传 granularity 给一个不收它的 service —— 现在
        # client lens 是真吃 granularity 的，改用 app_code 代表「不属于本视角」
        (ClientScope, "app_code=bi-report", "app_code"),
        # 对外应用不走角色包授权，摆个角色下拉只会误导
        (DataAppScope, "role_code=ecom-ops-analyst", "role_code"),
        (DataAppScope, "source=client", "source"),
        # 飞轮不读审计表，来源与角色对它毫无意义
        (FlywheelScope, "role_code=x", "role_code"),
        (FlywheelScope, "app_code=y", "app_code"),
        (OpsScope, "role_code=x", "role_code"),
    ],
)
def test_out_of_scope_filter_is_rejected(scope_cls, query, offender):
    with pytest.raises(VangoghError) as exc:
        _reject_out_of_scope(_req(query), scope_cls)
    assert exc.value.code == "UNSUPPORTED_FILTER"
    assert exc.value.http_status == 400
    assert offender in exc.value.details["unsupported"]
    # 报错必须告诉调用方本视角到底接受什么，否则只是换一种方式让人猜
    assert exc.value.details["accepts"]


@pytest.mark.parametrize(
    "scope_cls,query",
    [
        (ClientScope, "from=2026-08-01T00:00:00&to=2026-08-31T00:00:00"),
        (ClientScope, "role_code=ecom-ops-analyst&granularity=week"),
        (DataAppScope, "app_code=bi-report"),
        (FlywheelScope, "granularity=week"),
        (OpsScope, "actor=alice"),
    ],
)
def test_in_scope_filters_pass(scope_cls, query):
    _reject_out_of_scope(_req(query), scope_cls)  # 不抛即通过


def test_unrelated_query_params_are_not_rejected():
    """守卫只认 ANALYTICS_FILTER_KEYS —— 分页、缓存串之类不该被误伤。"""
    _reject_out_of_scope(_req("page=2&_t=1724740000"), ClientScope)


# --------------------------- 依赖工厂产出正确的 scope ---------------------------


async def test_client_scope_carries_role_code():
    """回归：旧 /analytics/roles 收下 role_code 却在 service 里硬传 None。"""
    scope = await client_scope(
        _req("role_code=ecom-ops-analyst"),
        from_ts=datetime(2026, 8, 1),
        to_ts=datetime(2026, 8, 31),
        granularity="day",
        role_code="ecom-ops-analyst",
    )
    assert scope.role_code == "ecom-ops-analyst"
    # 条件真的多了一条，不是收下就扔
    plain = ClientScope(start=scope.start, end=scope.end, granularity="day")
    assert len(scope.conds()) == len(plain.conds()) + 1


async def test_flywheel_scope_has_no_source_notion():
    scope = await flywheel_scope(
        _req(""), from_ts=datetime(2026, 8, 1), to_ts=datetime(2026, 8, 31),
        granularity="day",
    )
    assert isinstance(scope, FlywheelScope)
    # 它继承 _WindowScope 而不是 _AuditScope，所以连 conds() 都没有——误用是
    # 类型错误，不是运行时异常。
    assert not hasattr(scope, "conds")
    assert not hasattr(scope, "SOURCE")


async def test_ops_scope_filters_by_actor():
    scope = await ops_scope(
        _req("actor=alice"), from_ts=datetime(2026, 8, 1), to_ts=datetime(2026, 8, 31),
        granularity="day", actor="alice",
    )
    plain = OpsScope(start=scope.start, end=scope.end, granularity="day")
    assert len(scope.conds()) == len(plain.conds()) + 1


async def test_unknown_app_code_is_404_not_empty_data():
    """「筛了个不存在的应用」与「这个应用窗口内没调用」是两件事。"""
    from tests.unit.fake_db import FakeResult, FakeSession

    with pytest.raises(VangoghError) as exc:
        await data_app_scope(
            _req("app_code=ghost"),
            from_ts=datetime(2026, 8, 1),
            to_ts=datetime(2026, 8, 31),
            granularity="day",
            app_code="ghost",
            session=FakeSession([FakeResult([])]),
        )
    assert exc.value.code == "DATA_APP_NOT_FOUND"
    assert exc.value.http_status == 404
