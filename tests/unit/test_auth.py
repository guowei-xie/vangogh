from datetime import datetime

import pytest

from tests.unit.fake_db import FakeSession
from vangogh.common.auth import (
    TokenCtx,
    extract_bearer,
    generate_token,
    hash_token,
    resolve_role,
    touch_last_used,
)
from vangogh.common.errors import RoleNotGranted, TokenInvalid


class _Result:
    def __init__(self, row=None):
        self.row = row

    def scalar_one_or_none(self):
        return self.row

    def scalars(self):
        # 角色校验失败时 resolve_role 会再查一次可用角色编码
        return self

    def all(self):
        return ["ecom-ops-analyst"]


class _CaptureSession:
    def __init__(self, row=None):
        self.row = row
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return _Result(self.row)


def test_generate_and_hash():
    t = generate_token()
    assert len(t) >= 40
    h = hash_token(t)
    assert len(h) == 64
    assert hash_token(t) == h  # 幂等


def test_extract_bearer_ok():
    assert extract_bearer("Bearer abc.def") == "abc.def"


def test_extract_bearer_missing():
    with pytest.raises(TokenInvalid):
        extract_bearer(None)


def test_extract_bearer_bad_scheme():
    with pytest.raises(TokenInvalid):
        extract_bearer("Basic abc")


async def test_resolve_role_requires_active_role_pack():
    session = _CaptureSession(row=None)
    ctx = TokenCtx(
        token_id=1,
        token_hash="h",
        user_label="u",
        role_pack_ids=frozenset({10}),
    )

    with pytest.raises(RoleNotGranted) as exc:
        await resolve_role(session, ctx, "RP-OLD")  # type: ignore[arg-type]
    # 列出可用角色，模型才能把写错的编码改对
    assert exc.value.details["available_roles"] == ["ecom-ops-analyst"]
    assert "ecom-ops-analyst" in exc.value.message

    sql = str(session.statements[0].compile(compile_kwargs={"literal_binds": True}))
    assert "vangogh_role_packs.status = 'active'" in sql


async def test_touch_last_used_writes_first_used_at_once_via_coalesce():
    """``track_first_use`` 用 SQL 侧 COALESCE 写死首次使用时间。

    不先读后写：值只写第一次，且不会因并发鉴权互相覆盖。首次调用时
    ``last_used_at`` 必为 NULL，所以一定不会被 60s 节流拦掉。
    """
    from sqlalchemy.dialects import mysql

    from vangogh.common.models import Token

    session = FakeSession()
    await touch_last_used(
        session, Token, 1, None, datetime(2026, 8, 27), track_first_use=True
    )
    (stmt,) = session.statements
    sql = str(stmt.compile(dialect=mysql.dialect()))
    assert "last_used_at" in sql
    assert "first_used_at=coalesce(vangogh_tokens.first_used_at" in sql


async def test_touch_last_used_leaves_first_used_at_alone_by_default():
    """只有 Token 有这一列，所以默认不写——由调用方显式声明，不靠 hasattr 猜。"""
    from sqlalchemy.dialects import mysql

    from vangogh.common.models import Token

    session = FakeSession()
    await touch_last_used(session, Token, 1, None, datetime(2026, 8, 27))
    (stmt,) = session.statements
    assert "first_used_at" not in str(stmt.compile(dialect=mysql.dialect()))
