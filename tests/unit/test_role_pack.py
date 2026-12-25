"""role_pack 拼装与 manifest 哈希稳定性。"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from vangogh.admin.services import role_pack_svc
from vangogh.common.errors import VangoghError
from vangogh.common.hashing import canonical_json, sha256_tagged
from vangogh.gateway.role_pack import list_user_role_packs


def _checksum(manifest: dict) -> str:
    return sha256_tagged(canonical_json(manifest))


class _Result:
    def scalars(self):
        return self

    def all(self):
        return []


class _CaptureSession:
    def __init__(self):
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return _Result()


def test_checksum_stable():
    m1 = {"role": "x", "version": "2026.06.05.1", "tags": [{"a": 1}]}
    m2 = {"version": "2026.06.05.1", "tags": [{"a": 1}], "role": "x"}
    assert _checksum(m1) == _checksum(m2)


def test_checksum_changes_on_diff():
    m1 = {"role": "x", "version": "2026.06.05.1"}
    m2 = {"role": "x", "version": "v2"}
    assert _checksum(m1) != _checksum(m2)


async def test_list_user_role_packs_only_lists_active_packs():
    session = _CaptureSession()

    assert await list_user_role_packs(session, frozenset({1, 2})) == []  # type: ignore[arg-type]

    sql = str(session.statements[0].compile(compile_kwargs={"literal_binds": True}))
    assert "vangogh_role_packs.status = 'active'" in sql


def _pack(id_: int, code: str, current: str | None):
    from vangogh.common.models import RolePack

    return RolePack(id=id_, code=code, name=code, description="", status="active",
                    current_version=current)


async def test_list_role_packs_reports_pinned_version_like_get_role_pack():
    """固定了版本的 token：问版本的接口要报固定版本，和下载接口给的一致。"""
    from .fake_db import FakeResult, FakeSession

    session = FakeSession([
        FakeResult([_pack(1, "a", "v3"), _pack(2, "b", "v9")]),
        FakeResult([(1, "v1")]),                          # token 在角色 a 上固定了 v1
        FakeResult([(1, "v1"), (1, "v3"), (2, "v9")]),    # 存在的版本行
    ])
    out = await list_user_role_packs(session, frozenset({1, 2}), token_id=5)  # type: ignore[arg-type]
    assert {r["code"]: r["current_version"] for r in out} == {"a": "v1", "b": "v9"}


async def test_list_role_packs_skips_roles_without_usable_version():
    from .fake_db import FakeResult, FakeSession

    session = FakeSession([
        FakeResult([_pack(1, "never_released", None), _pack(2, "ok", "v2"), _pack(3, "orphan", "v7")]),
        FakeResult([]),
        FakeResult([(2, "v2")]),  # orphan 的 v7 版本行不存在
    ])
    out = await list_user_role_packs(session, frozenset({1, 2, 3}), token_id=5)  # type: ignore[arg-type]
    assert [r["code"] for r in out] == ["ok"]


async def test_dangling_pin_falls_back_to_current_version():
    from .fake_db import FakeResult, FakeSession

    session = FakeSession([
        FakeResult([_pack(1, "a", "v3")]),
        FakeResult([(1, "v0-deleted")]),
        FakeResult([(1, "v3")]),
    ])
    out = await list_user_role_packs(session, frozenset({1}), token_id=5)  # type: ignore[arg-type]
    assert out[0]["current_version"] == "v3"


# ---------------- archive_role_pack ----------------

def _scalar(value) -> MagicMock:
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    r.scalar_one.return_value = value
    return r


def _scalars_all(values: list) -> MagicMock:
    r = MagicMock()
    r.scalars.return_value.all.return_value = values
    return r


def _role(*, code: str = "test_pack", status: str = "draft", current_version: str | None = None) -> MagicMock:
    rp = MagicMock()
    rp.id = 7
    rp.code = code
    rp.name = "测试角色包"
    rp.status = status
    rp.current_version = current_version
    return rp


def _make_session(execute_side_effects: list) -> AsyncMock:
    s = AsyncMock()
    s.execute = AsyncMock(side_effect=execute_side_effects)
    s.commit = AsyncMock()
    return s


async def test_archive_role_pack_rejects_mismatched_confirmation_code():
    session = _make_session([])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.archive_role_pack(session, "test_pack", "test_pak")
    assert exc.value.code == "CONFIRMATION_MISMATCH"
    assert exc.value.http_status == 400
    session.execute.assert_not_called()
    session.commit.assert_not_called()


async def test_archive_role_pack_404_when_missing():
    session = _make_session([_scalar(None)])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.archive_role_pack(session, "test_pack", "test_pack")
    assert exc.value.code == "ROLE_PACK_NOT_FOUND"
    session.commit.assert_not_called()


async def test_archive_role_pack_already_archived():
    session = _make_session([_scalar(_role(status="archived"))])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.archive_role_pack(session, "test_pack", "test_pack")
    assert exc.value.code == "ROLE_PACK_ALREADY_ARCHIVED"
    assert exc.value.http_status == 409
    session.commit.assert_not_called()


async def test_archive_role_pack_blocks_active_status():
    session = _make_session([_scalar(_role(status="active", current_version="2026.06.05.1"))])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.archive_role_pack(session, "test_pack", "test_pack")
    assert exc.value.code == "ROLE_PACK_ACTIVE"
    assert exc.value.http_status == 422
    session.commit.assert_not_called()


async def test_archive_role_pack_blocks_released_versions():
    session = _make_session([
        _scalar(_role(status="draft")),
        _scalars_all(["2026.06.05.1", "v2"]),
    ])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.archive_role_pack(session, "test_pack", "test_pack")
    assert exc.value.code == "ROLE_PACK_HAS_RELEASED_VERSION"
    assert exc.value.http_status == 422
    assert exc.value.details == {"released_versions": ["2026.06.05.1", "v2"]}
    session.commit.assert_not_called()


async def test_archive_role_pack_blocks_bound_tokens():
    session = _make_session([
        _scalar(_role(status="draft")),
        _scalars_all([]),  # 无 released 版本
        _scalar(3),  # COUNT(*) of bound tokens
        _scalars_all([10, 11, 12]),  # LIMIT 6 preview
    ])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.archive_role_pack(session, "test_pack", "test_pack")
    assert exc.value.code == "ROLE_PACK_HAS_BOUND_TOKENS"
    assert exc.value.http_status == 422
    assert exc.value.details == {"bound_token_ids": [10, 11, 12], "bound_token_total": 3}
    session.commit.assert_not_called()


async def test_archive_role_pack_happy_path():
    role = _role(status="draft", current_version="2026.06.05.1")
    session = _make_session([
        _scalar(role),
        _scalars_all([]),
        _scalar(0),  # COUNT(*) bound tokens = 0
    ])

    result = await role_pack_svc.archive_role_pack(session, "test_pack", "test_pack")

    assert result == {"ok": True, "code": "test_pack", "status": "archived"}
    assert role.status == "archived"
    assert role.current_version is None
    session.commit.assert_awaited_once()


# ---------------- patch_role_pack_meta ----------------


async def test_patch_role_pack_meta_rejects_empty_payload():
    session = _make_session([])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.patch_role_pack_meta(
            session, "test_pack", name=None, description=None
        )
    assert exc.value.code == "ROLE_PACK_PATCH_EMPTY"
    assert exc.value.http_status == 422
    session.execute.assert_not_called()
    session.commit.assert_not_called()


async def test_patch_role_pack_meta_404_when_missing():
    session = _make_session([_scalar(None)])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.patch_role_pack_meta(
            session, "test_pack", name=None, description="hello"
        )
    assert exc.value.code == "ROLE_PACK_NOT_FOUND"
    session.commit.assert_not_called()


async def test_patch_role_pack_meta_updates_description_only():
    role = _role(status="active", current_version="2026.06.05.1")
    role.description = "old"
    session = _make_session([_scalar(role)])

    result = await role_pack_svc.patch_role_pack_meta(
        session, "test_pack", name=None, description="new routing summary"
    )

    assert role.name == "测试角色包"  # 未传 name 时保持
    assert role.description == "new routing summary"
    assert result == {
        "ok": True,
        "code": "test_pack",
        "name": "测试角色包",
        "description": "new routing summary",
    }
    session.commit.assert_awaited_once()


async def test_patch_role_pack_meta_clears_description_with_empty_string():
    role = _role(status="draft")
    role.description = "stale"
    session = _make_session([_scalar(role)])

    result = await role_pack_svc.patch_role_pack_meta(
        session, "test_pack", name=None, description=""
    )

    assert role.description == ""
    assert result["description"] == ""
    session.commit.assert_awaited_once()


# ---------------- update_draft_version ----------------

from datetime import datetime  # noqa: E402

from vangogh.admin.schemas import ComposeVersionReq  # noqa: E402


def _req(version: str = "2026.06.05.1") -> ComposeVersionReq:
    return ComposeVersionReq(version=version, system_prompt_code="sp__system_prompt")


def _version_row(*, version: str = "2026.06.05.1", ever_released_at: datetime | None = None) -> MagicMock:
    v = MagicMock()
    v.version = version
    v.status = "draft"
    v.manifest_json = {"stale": True}
    v.checksum = "old-checksum"
    v.change_summary = "old"
    v.released_at = None
    v.ever_released_at = ever_released_at
    return v


async def test_update_draft_version_404_when_version_missing():
    session = _make_session([
        _scalar(_role()),
        _scalar(None),
    ])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.update_draft_version(session, "test_pack", "2026.06.05.1", _req())
    assert exc.value.code == "VERSION_NOT_FOUND"
    assert exc.value.http_status == 404
    session.commit.assert_not_called()


async def test_update_draft_version_blocks_when_ever_released():
    released_ts = datetime(2026, 1, 1, 0, 0, 0)
    session = _make_session([
        _scalar(_role()),
        _scalar(_version_row(ever_released_at=released_ts)),
    ])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.update_draft_version(session, "test_pack", "2026.06.05.1", _req())
    assert exc.value.code == "VERSION_NOT_EDITABLE"
    assert exc.value.http_status == 409
    assert exc.value.details == {"ever_released_at": released_ts.isoformat()}
    session.commit.assert_not_called()


async def test_update_draft_version_happy_path(monkeypatch):
    role = _role()
    v = _version_row()
    session = _make_session([
        _scalar(role),
        _scalar(v),
    ])

    async def fake_build_manifest(session_arg, role_arg, req_arg):
        assert role_arg is role
        assert req_arg.version == "2026.06.05.1"
        return {"role": role.code, "version": req_arg.version, "checksum": "new-checksum"}

    async def fake_replace_table_acl(session_arg, role_arg, req_arg):
        return None

    monkeypatch.setattr(role_pack_svc, "_build_manifest", fake_build_manifest)
    monkeypatch.setattr(role_pack_svc, "_replace_table_acl", fake_replace_table_acl)

    result = await role_pack_svc.update_draft_version(
        session, "test_pack", "2026.06.05.1", _req()
    )

    assert result == {
        "role_pack_id": role.id, "version": "2026.06.05.1",
        "checksum": "new-checksum", "warnings": [],
    }
    assert v.manifest_json == {"role": role.code, "version": "2026.06.05.1", "checksum": "new-checksum"}
    assert v.checksum == "new-checksum"
    assert v.change_summary is None  # 来自 _req() 默认值
    assert v.status == "draft"  # 不动 status
    assert v.released_at is None
    assert v.ever_released_at is None
    session.commit.assert_awaited_once()


# ---------------- unrelease_version ----------------


def _released_version_row(version: str = "2026.06.05.1") -> MagicMock:
    v = MagicMock()
    v.version = version
    v.status = "released"
    v.released_at = datetime(2026, 5, 1, 0, 0, 0)
    v.ever_released_at = datetime(2026, 5, 1, 0, 0, 0)
    return v


async def test_unrelease_version_404_when_role_missing():
    session = _make_session([_scalar(None)])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.unrelease_version(session, "test_pack", "2026.06.05.1")
    assert exc.value.code == "ROLE_PACK_NOT_FOUND"
    assert exc.value.http_status == 404
    session.commit.assert_not_called()


async def test_unrelease_version_404_when_version_missing():
    session = _make_session([_scalar(_role(status="active", current_version="v1")), _scalar(None)])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.unrelease_version(session, "test_pack", "v1")
    assert exc.value.code == "VERSION_NOT_FOUND"
    assert exc.value.http_status == 404
    session.commit.assert_not_called()


async def test_unrelease_version_rejects_non_released():
    v = _released_version_row()
    v.status = "draft"
    session = _make_session([_scalar(_role(status="draft")), _scalar(v)])
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.unrelease_version(session, "test_pack", v.version)
    assert exc.value.code == "VERSION_NOT_RELEASED"
    assert exc.value.http_status == 409
    assert exc.value.details == {"status": "draft"}
    session.commit.assert_not_called()


async def test_unrelease_version_happy_path():
    role = _role(status="active", current_version="2026.06.05.1")
    v = _released_version_row()
    session = _make_session([_scalar(role), _scalar(v)])

    result = await role_pack_svc.unrelease_version(session, "test_pack", v.version)

    assert v.status == "draft"
    assert role.status == "draft"
    assert role.current_version is None
    assert result == {
        "ok": True,
        "code": "test_pack",
        "version": v.version,
        "status": "draft",
    }
    session.commit.assert_awaited_once()


# ---------------- _compose_system_prompt ----------------


def test_compose_system_prompt_prepends_global():
    role = "# 角色\n角色内容..."
    global_ = "# 全局\n约束..."
    out = role_pack_svc._compose_system_prompt(role, global_)
    assert out.startswith("# 全局")
    assert out.endswith(role)
    assert "\n\n---\n\n" in out


def test_compose_system_prompt_passthrough_when_global_missing():
    role = "# 角色\n详情..."
    assert role_pack_svc._compose_system_prompt(role, None) == role
    assert role_pack_svc._compose_system_prompt(role, "") == role
    assert role_pack_svc._compose_system_prompt(role, "   \n\t") == role


# ---------------- release_version：已下线表 ----------------


async def test_release_version_rejects_draft_referencing_archived_table():
    """草稿早于表下线组好：发布时再拦，不让生效版本授权已下线的表。"""
    from vangogh.common.models import TablesMeta

    v = _released_version_row()
    v.status = "draft"
    v.manifest_json = {"table_acl": [{"table_name": "t_old"}, {"table_name": "t_ok"}]}
    archived = TablesMeta(name="t_old", enabled=False)
    session = _make_session(
        [_scalar(_role(status="active")), _scalar(v), _scalars_all([archived])]
    )
    with pytest.raises(VangoghError) as exc:
        await role_pack_svc.release_version(session, "test_pack", v.version)
    assert exc.value.code == "ASSET_DISABLED"
    assert exc.value.http_status == 422
    assert exc.value.details["disabled_codes"] == ["t_old"]
    assert v.status == "draft"
    session.commit.assert_not_called()
