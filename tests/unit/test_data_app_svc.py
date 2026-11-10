"""data_app_svc 关键路径单测。

守护点：key 签发返回明文但库中只存 SHA256 + prefix 正确；
模板白名单校验拒收不存在的 code；free_sql 关闭时外部 /query 403
（路由层守卫，见 test_external_api_routes 一并覆盖）。
"""
from __future__ import annotations

import pytest

from vangogh.admin.schemas import CreateDataAppKeyReq, TableAclEntry
from vangogh.admin.services import data_app_svc
from vangogh.common.auth import hash_token
from vangogh.common.errors import VangoghError
from vangogh.common.models import DataApp, DataAppApiKey
from tests.unit.fake_db import FakeResult, FakeSession


def _app() -> DataApp:
    return DataApp(id=7, code="bi-report", name="BI", status="active", allow_free_sql=False)


async def test_issue_key_plaintext_once_hash_stored():
    session = FakeSession([FakeResult([_app()])])
    out = await data_app_svc.issue_key(
        session,  # type: ignore[arg-type]
        7,
        CreateDataAppKeyReq(name="prod", expires_in_days=None),
    )
    assert out["api_key"].startswith("dak_")
    assert len(out["api_key"]) > 40
    assert out["key_prefix"] == out["api_key"][:12]
    assert out["expires_at"] is None

    (stored,) = [r for r in session.added if isinstance(r, DataAppApiKey)]
    # 库中只有 SHA256，与明文可验证对应
    assert stored.key_hash == hash_token(out["api_key"])
    assert stored.key_hash != out["api_key"]
    assert stored.name == "prod"
    assert stored.status == "active"


async def test_issue_key_expiry_days():
    session = FakeSession([FakeResult([_app()])])
    out = await data_app_svc.issue_key(
        session,  # type: ignore[arg-type]
        7,
        CreateDataAppKeyReq(name=None, expires_in_days=30),
    )
    assert out["expires_at"] is not None


async def test_issue_key_app_not_found():
    session = FakeSession([FakeResult([])])
    with pytest.raises(VangoghError) as exc:
        await data_app_svc.issue_key(
            session,  # type: ignore[arg-type]
            999,
            CreateDataAppKeyReq(),
        )
    assert exc.value.code == "DATA_APP_NOT_FOUND"


async def test_replace_templates_rejects_unknown_code():
    session = FakeSession(
        [
            FakeResult([_app()]),       # _get_app
            FakeResult(["tpl_known"]),  # SqlTemplate.code 命中集
        ]
    )
    with pytest.raises(VangoghError) as exc:
        await data_app_svc.replace_templates(
            session,  # type: ignore[arg-type]
            7,
            ["tpl_known", "tpl_ghost"],
        )
    assert exc.value.code == "TEMPLATE_NOT_FOUND"
    assert exc.value.details == {"missing": ["tpl_ghost"]}


# ---------------------------------------------------------------------------
# 试跑链路：ACL 必须在渲染之前加载
# ---------------------------------------------------------------------------


async def test_dry_run_template_loads_acl_before_render(monkeypatch):
    """锁住一处 2 行重排，别被回退掉。

    模板渲染要用 ACL 派生标识符（列名）白名单。本函数原先是"先渲染、后加载 ACL"，
    与 MCP / 对外取数两条链路的时序相反——那样渲染期拿不到 ACL，标识符白名单就无从
    构造（只能退化成不校验，等于把注入面敞开）。
    """
    from vangogh.admin.schemas import DataAppDryRunReq
    from vangogh.admin.services import data_app_svc
    from vangogh.common.models import SqlTemplate
    from vangogh.common.sql_guard import RoleACL

    calls: list[str] = []
    sentinel_acl = RoleACL(role_code="bi-report", allowed_tables={"t_sales": ["*"]})

    class _App:
        id = 7
        code = "bi-report"

    async def _fake_get_app(*_a, **_k):
        return _App()

    async def _fake_resolve_tpl(*_a, **_k):
        return SqlTemplate(
            code="tpl_dim", name="维度", sql="SELECT 1", params_schema=[]
        )

    async def _fake_load_acl(*_a, **_k):
        calls.append("load_acl")
        return sentinel_acl

    async def _fake_render(_session, acl, row, _params):
        calls.append("render")
        # 渲染拿到的必须就是刚加载的那个 ACL，不能是 None 或空壳
        assert acl is sentinel_acl
        # 收口成 render_template_row 后，template_code 来自权威的 row.code
        assert row.code == "tpl_dim"
        return "SELECT 1"

    async def _fake_run(*_a, **_k):
        calls.append("run")
        return {"columns": [], "rows": []}

    monkeypatch.setattr(data_app_svc, "_get_app", _fake_get_app)
    monkeypatch.setattr(data_app_svc, "resolve_app_template", _fake_resolve_tpl)
    monkeypatch.setattr(data_app_svc, "load_app_acl", _fake_load_acl)
    monkeypatch.setattr(data_app_svc, "render_template_row", _fake_render)
    monkeypatch.setattr(data_app_svc, "run_guarded_select", _fake_run)

    await data_app_svc.dry_run(
        None,
        7,
        DataAppDryRunReq(mode="template", template_code="tpl_dim", params={}),
        "ops",
    )
    assert calls == ["load_acl", "render", "run"]



# ---------------------------------------------------------------------------
# ACL 替换
# ---------------------------------------------------------------------------


async def test_replace_acl_writes_every_entry():
    """重复表名不在这一层拦——闸门挂在 ReplaceDataAppAclReq.entries 的类型上，
    见 test_table_acl_validation.py。这里只管落库内容对不对。"""
    session = FakeSession([FakeResult([_app()])])  # _get_app
    out = await data_app_svc.replace_acl(  # type: ignore[arg-type]
        session,
        7,
        [
            TableAclEntry(table_name="a", denied_columns=["id_card"]),
            TableAclEntry(table_name="b"),
        ],
    )
    assert out == {"count": 2}
    assert [(r.table_name, r.allowed_columns) for r in session.added] == [
        ("a", ["!id_card"]),
        ("b", []),
    ]
    assert session.committed is True


async def test_replace_acl_rejects_archived_table():
    """与 compose 同口径：已下线的表不能再被授权给数据应用。"""
    from vangogh.common.models import TablesMeta

    session = FakeSession(
        [FakeResult([_app()]), FakeResult([TablesMeta(name="a", enabled=False)])]
    )
    with pytest.raises(VangoghError) as exc:
        await data_app_svc.replace_acl(  # type: ignore[arg-type]
            session, 7, [TableAclEntry(table_name="a"), TableAclEntry(table_name="b")]
        )
    assert exc.value.code == "ASSET_DISABLED"
    assert exc.value.details["disabled_codes"] == ["a"]
    assert session.added == []
    assert session.committed is False
