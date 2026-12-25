"""绑定角色运营在角色包上的收敛（scope_svc + routes/role_packs）。

读：只见本角色包，其它 404。写：只可对本角色包 compose / update_draft / release，
其余动作 403；新版本的表范围不得超出当前已发布版本。scope=None 零查询放行。
"""
from __future__ import annotations

import pytest

from vangogh.admin.auth import AdminPrincipal
from vangogh.admin.routes import role_packs as rp_routes
from vangogh.admin.schemas import CreateRolePackReq, RolePackOperatorBindReq
from vangogh.admin.services import scope_svc
from vangogh.common.errors import ScopeDenied, VangoghError
from vangogh.common.models import ChangeProposal, RolePack
from vangogh.common.permissions import PERMISSION_CODES

from .fake_db import FakeResult, FakeSession


def _principal(bound: int | None = None) -> AdminPrincipal:
    return AdminPrincipal(
        username="ops",
        display_name="ops",
        is_super=False,
        permission_codes=PERMISSION_CODES,
        source="token",
        user_id=1,
        bound_role_pack_id=bound,
    )


def _rp(id: int, code: str) -> RolePack:
    return RolePack(id=id, code=code, name=code.upper(), status="active")


def _acl(table: str, denied=(), row_filter=None) -> dict:
    return {
        "table_name": table,
        "allowed_columns": [f"!{c}" for c in denied],
        "row_filter_sql": row_filter,
    }


# ---------------- 动作白名单 ----------------
async def test_action_unscoped_runs_no_query():
    session = FakeSession()
    await scope_svc.ensure_role_pack_action(session, "a", "archive", None)
    assert session.statements == []


@pytest.mark.parametrize("action", sorted(scope_svc.OPERATOR_ROLE_PACK_ACTIONS))
async def test_delegated_action_on_own_pack_allowed(action):
    session = FakeSession(results=[FakeResult([_rp(1, "a")])])
    await scope_svc.ensure_role_pack_action(session, "a", action, 1)


@pytest.mark.parametrize(
    "action",
    ["patch_meta", "archive", "restore", "unrelease", "assignment", "bind_operator", "unbind_operator"],
)
async def test_non_delegated_action_on_own_pack_denied(action):
    session = FakeSession(results=[FakeResult([_rp(1, "a")])])
    with pytest.raises(ScopeDenied) as ei:
        await scope_svc.ensure_role_pack_action(session, "a", action, 1)
    assert ei.value.details["reason"] == "role_pack_action"
    assert ei.value.details["action"] == action


@pytest.mark.parametrize("action", ["release", "archive"])
async def test_any_action_on_foreign_pack_is_404(action):
    session = FakeSession(results=[FakeResult([_rp(2, "b")])])
    with pytest.raises(VangoghError) as ei:
        await scope_svc.ensure_role_pack_action(session, "b", action, 1)
    assert ei.value.http_status == 404
    assert ei.value.code == "ROLE_PACK_NOT_FOUND"


async def test_create_denied_for_bound_operator():
    session = FakeSession(results=[FakeResult([])])
    with pytest.raises(ScopeDenied):
        await rp_routes.create_role_pack(
            CreateRolePackReq(code="new_role", name="新角色"),
            session=session,
            principal=_principal(bound=1),
        )
    assert not session.added


async def test_bind_operator_denied_even_on_own_pack():
    session = FakeSession(results=[FakeResult([_rp(1, "a")])])
    with pytest.raises(ScopeDenied):
        await rp_routes.bind_role_pack_operator(
            "a",
            RolePackOperatorBindReq(admin_user_id=9),
            session=session,
            principal=_principal(bound=1),
        )
    assert not session.committed


# ---------------- 读 ----------------
async def test_readable_own_ok_foreign_404():
    await scope_svc.ensure_role_pack_readable(
        FakeSession(results=[FakeResult([_rp(1, "a")])]), "a", 1
    )
    with pytest.raises(VangoghError) as ei:
        await scope_svc.ensure_role_pack_readable(
            FakeSession(results=[FakeResult([_rp(2, "b")])]), "b", 1
        )
    assert ei.value.http_status == 404


async def test_get_foreign_role_pack_404():
    session = FakeSession(results=[FakeResult([_rp(2, "b")])])
    with pytest.raises(VangoghError) as ei:
        await rp_routes.get_role_pack("b", session=session, principal=_principal(bound=1))
    assert ei.value.http_status == 404


async def test_list_role_packs_filters_to_bound():
    session = FakeSession(results=[FakeResult([_rp(1, "a")])])
    rows = await rp_routes.list_role_packs(
        archived=None, session=session, principal=_principal(bound=1)
    )
    assert [r["code"] for r in rows] == ["a"]
    assert "role_packs.id" in str(session.statements[0])


# ---------------- 表范围上限 ----------------
async def _check(baseline, new, scope=1):
    results = [FakeResult([{"table_acl": baseline}] if baseline is not None else [])]
    await scope_svc.ensure_table_acl_within_released(
        FakeSession(results=results), role_code="a", table_acl=new, scope_role_pack_id=scope
    )


async def test_acl_unscoped_runs_no_query():
    session = FakeSession()
    await scope_svc.ensure_table_acl_within_released(
        session, role_code="a", table_acl=[_acl("t_new")], scope_role_pack_id=None
    )
    assert session.statements == []


async def test_acl_same_or_narrower_allowed():
    base = [_acl("t1", denied=["phone"]), _acl("t2")]
    await _check(base, base)
    await _check(base, [_acl("t1", denied=["phone", "id_card"])])  # 少一张表、多禁一列


async def test_acl_added_table_denied():
    with pytest.raises(ScopeDenied) as ei:
        await _check([_acl("t1")], [_acl("t1"), _acl("t2")])
    assert ei.value.details["reason"] == "acl_expand"
    assert ei.value.details["added_tables"] == ["t2"]


async def test_acl_opened_column_denied():
    with pytest.raises(ScopeDenied) as ei:
        await _check([_acl("t1", denied=["phone", "id_card"])], [_acl("t1", denied=["phone"])])
    assert ei.value.details["opened_columns"] == {"t1": ["id_card"]}


async def test_acl_denied_columns_alias_is_not_an_expansion():
    # 提案修订里的原始 payload 用 denied_columns 别名；与基线的 "!phone" 等价，不算放开
    await _check(
        [_acl("t1", denied=["phone"])],
        [{"table_name": "t1", "denied_columns": ["phone"]}],
    )
    with pytest.raises(ScopeDenied):
        await _check([_acl("t1", denied=["phone"])], [{"table_name": "t1", "denied_columns": []}])


async def test_acl_changed_row_filter_denied():
    with pytest.raises(ScopeDenied) as ei:
        await _check([_acl("t1", row_filter="dept = 'L1'")], [_acl("t1")])
    assert ei.value.details["changed_row_filters"] == ["t1"]


async def test_acl_no_released_version_denies_any_table():
    with pytest.raises(ScopeDenied) as ei:
        await _check(None, [_acl("t1")])
    assert ei.value.details["has_released_version"] is False
    await _check(None, [])  # 不带表的版本不构成扩权


# ---------------- 无归属提案的归属 ----------------
def _proposal(**kw) -> ChangeProposal:
    base = dict(id=1, target_kind="metric", target_code="mq_new", kind="new", status="proposed")
    return ChangeProposal(**{**base, **kw})


_EMPTY_IMPACT = [FakeResult([]), FakeResult([])]


async def test_unowned_proposal_visible_to_creator_only():
    p = _proposal(created_by="ops")
    assert await scope_svc.is_proposal_visible(
        FakeSession(results=list(_EMPTY_IMPACT)), p, scope_role_pack_id=1, actor="ops"
    )
    assert not await scope_svc.is_proposal_visible(
        FakeSession(results=list(_EMPTY_IMPACT)), p, scope_role_pack_id=1, actor="other"
    )


async def test_unowned_proposal_visible_via_own_material():
    p = _proposal(created_by="someone", source_material_id=7)
    own = FakeSession(results=[*_EMPTY_IMPACT, FakeResult([1])])
    assert await scope_svc.is_proposal_visible(own, p, scope_role_pack_id=1, actor="ops")
    foreign = FakeSession(results=[*_EMPTY_IMPACT, FakeResult([2])])
    assert not await scope_svc.is_proposal_visible(foreign, p, scope_role_pack_id=1, actor="ops")


async def test_global_asset_proposal_invisible_to_bound():
    p = _proposal(target_kind="system_agent", target_code="data-collector", created_by="ops")
    assert not await scope_svc.is_proposal_visible(
        FakeSession(), p, scope_role_pack_id=1, actor="ops"
    )
    assert await scope_svc.is_proposal_visible(
        FakeSession(), p, scope_role_pack_id=None, actor="ops"
    )


async def test_land_unowned_proposal_by_non_owner_denied():
    p = _proposal(created_by="someone")
    with pytest.raises(ScopeDenied) as ei:
        await scope_svc.ensure_can_land(
            FakeSession(results=list(_EMPTY_IMPACT)),
            target_kind=p.target_kind,
            target_code=p.target_code,
            scope_role_pack_id=1,
            proposal=p,
            actor="ops",
        )
    assert ei.value.details["reason"] == "not_owner"


async def test_land_direct_write_on_new_code_still_allowed():
    # 资产直写不传 proposal：全新 code 影响域为空照旧放行
    await scope_svc.ensure_can_land(
        FakeSession(results=list(_EMPTY_IMPACT)),
        target_kind="metric",
        target_code="mq_new",
        scope_role_pack_id=1,
    )


# ---------------- 他人专属提示词 ----------------
def test_is_foreign_role_prompt():
    assert scope_svc.is_foreign_role_prompt("b__system_prompt", "a")
    assert not scope_svc.is_foreign_role_prompt("a__system_prompt", "a")
    assert not scope_svc.is_foreign_role_prompt(scope_svc.GLOBAL_SYSTEM_PROMPT_CODE, "a")
    assert not scope_svc.is_foreign_role_prompt("shared_prompt", "a")
