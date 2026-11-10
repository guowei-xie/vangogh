"""反馈池/素材池按角色包隔离（数据域 scope）。

规则：超管全量；非超管有绑定 → 仅本角色包（范围外统一 404 防枚举）；
role_pack_id 为 NULL 的老数据只有全量视角可见。
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from vangogh.admin.auth import AdminPrincipal
from vangogh.admin.routes.feedback import _require_feedback, list_feedback
from vangogh.admin.services import feedback_material_svc
from vangogh.common.errors import VangoghError
from vangogh.common.models import Feedback, FeedbackMaterial
from vangogh.common.permissions import PERMISSION_CODES


def _principal(*, is_super: bool = False, bound: int | None = None) -> AdminPrincipal:
    return AdminPrincipal(
        username="ops",
        display_name="ops",
        is_super=is_super,
        permission_codes=PERMISSION_CODES,
        source="token",
        user_id=1,
        bound_role_pack_id=bound,
    )


def _scalar(value):
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    return r


def _scalars_all(values):
    r = MagicMock()
    r.scalars.return_value.all.return_value = values
    return r


# ---------------- scoped_role_pack_id 三规则 ----------------
def test_scope_rules():
    assert _principal(is_super=True, bound=7).scoped_role_pack_id is None
    assert _principal(bound=7).scoped_role_pack_id == 7
    assert _principal().scoped_role_pack_id is None


# ---------------- 反馈池 ----------------
async def test_require_feedback_scope_mismatch_is_404():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar(Feedback(id=5, role_pack_id=2)))
    with pytest.raises(VangoghError) as ei:
        await _require_feedback(session, 5, scope_role_pack_id=1)
    assert ei.value.code == "FEEDBACK_NOT_FOUND"
    assert ei.value.http_status == 404


async def test_require_feedback_scope_match_returns_row():
    row = Feedback(id=5, role_pack_id=1)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar(row))
    assert await _require_feedback(session, 5, scope_role_pack_id=1) is row


async def test_require_feedback_null_role_pack_hidden_from_scoped():
    """role_pack_id 为 NULL 的老反馈：受限运营不可见，全量视角可见。"""
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar(Feedback(id=5, role_pack_id=None)))
    with pytest.raises(VangoghError):
        await _require_feedback(session, 5, scope_role_pack_id=1)

    session.execute = AsyncMock(return_value=_scalar(Feedback(id=5, role_pack_id=None)))
    row = await _require_feedback(session, 5, scope_role_pack_id=None)
    assert row.id == 5


async def test_list_feedback_applies_scope_where():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalars_all([]))
    await list_feedback(status=None, session=session, principal=_principal(bound=7))
    stmt = session.execute.call_args.args[0]
    # WHERE 里出现 role_pack_id 绑定参数（SELECT 列名恒含 role_pack_id，须查 `= :` 形式）。
    assert "role_pack_id = :" in str(stmt)


async def test_list_feedback_unscoped_has_no_role_pack_filter():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalars_all([]))
    await list_feedback(status=None, session=session, principal=_principal())
    stmt = session.execute.call_args.args[0]
    assert "role_pack_id = :" not in str(stmt)


# ---------------- 素材池 ----------------
def _material(role_pack_id: int | None = 1) -> FeedbackMaterial:
    return FeedbackMaterial(
        id=11,
        source_feedback_id=7,
        batch_id="b",
        role_pack_id=role_pack_id,
        candidates_json=[],
        status="available",
        consume_count=0,
    )


async def test_require_material_scope_mismatch_is_404():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar(_material(role_pack_id=2)))
    with pytest.raises(VangoghError) as ei:
        await feedback_material_svc._require_material(session, 11, scope_role_pack_id=1)
    assert ei.value.code == "FM_NOT_FOUND"


async def test_require_material_null_role_pack_hidden_from_scoped():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar(_material(role_pack_id=None)))
    with pytest.raises(VangoghError):
        await feedback_material_svc._require_material(session, 11, scope_role_pack_id=1)


async def test_list_materials_applies_scope_where():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalars_all([]))
    await feedback_material_svc.list_materials(session, scope_role_pack_id=7)
    stmt = session.execute.call_args.args[0]
    assert "role_pack_id = :" in str(stmt)


async def test_archive_material_out_of_scope_is_404():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar(_material(role_pack_id=2)))
    with pytest.raises(VangoghError) as ei:
        await feedback_material_svc.archive_material(
            session, 11, actor="ops", scope_role_pack_id=1
        )
    assert ei.value.code == "FM_NOT_FOUND"
    session.commit.assert_not_awaited()


async def test_propose_from_material_out_of_scope_is_404():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar(_material(role_pack_id=2)))
    with pytest.raises(VangoghError) as ei:
        await feedback_material_svc.propose_from_material(
            session,
            material_id=11,
            target_kind="metric",
            target_code="x",
            kind="update",
            payload={},
            agent_label="ops",
            created_by="ops",
            scope_role_pack_id=1,
        )
    assert ei.value.code == "FM_NOT_FOUND"
