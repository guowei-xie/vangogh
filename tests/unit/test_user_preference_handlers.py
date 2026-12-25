"""user-preference handler 行为：

- get_preference: 未初始化返 empty / 命中 local_version 返 not_modified / 否则返完整内容
- put_preference: 首次写入要求 base_version=0 / 乐观锁 base_version 不匹配 → PREF_CONFLICT
- put_preference: 内容未变 → unchanged，不递增 version
- put_preference: 内容与服务端相同 → unchanged（不论 base_version）
- put_preference: 超过 1000 字 → PREF_TOO_LARGE

Handler 内只动 session 行为；用 MagicMock 模拟 SQLAlchemy 调用链，跟
test_feedback_e2e 同一套路；避免引入真实 DB。
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from vangogh.common.auth import TokenCtx
from vangogh.common.errors import VangoghError
from vangogh.common.hashing import sha256_hex
from vangogh.gateway.mcp_handlers import (
    GetPreferenceReq,
    PutPreferenceReq,
    get_preference,
    put_preference,
)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _ctx(token_id: int = 7) -> TokenCtx:
    return TokenCtx(
        token_id=token_id,
        token_hash="x" * 64,
        user_label="alice",
        role_pack_ids=frozenset(),
    )


def _scalar(value) -> MagicMock:
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    return r


def _pref_row(token_id: int, content: str, version: int) -> MagicMock:
    row = MagicMock()
    row.token_id = token_id
    row.content = content
    row.content_hash = sha256_hex(content)
    row.version = version
    row.source_client = "claude"
    row.sync_enabled = True
    row.updated_at = None
    return row


def _session_with(*results) -> AsyncMock:
    s = AsyncMock()
    s.execute = AsyncMock(side_effect=list(results))
    s.add = MagicMock()
    s.commit = AsyncMock()
    return s


def test_get_preference_empty_when_no_row():
    session = _session_with(_scalar(None))
    resp = _run(get_preference(session, _ctx(), GetPreferenceReq()))
    assert resp["status"] == "empty"
    assert resp["version"] == 0
    assert resp["content"] == ""


def test_get_preference_not_modified_on_local_version_match():
    row = _pref_row(7, "# hi", 3)
    session = _session_with(_scalar(row))
    resp = _run(get_preference(session, _ctx(), GetPreferenceReq(local_version=3)))
    assert resp["status"] == "not_modified"
    assert resp["version"] == 3
    assert "content" not in resp  # not_modified 不带 content


def test_get_preference_returns_content():
    row = _pref_row(7, "# pref\n- foo", 5)
    session = _session_with(_scalar(row))
    resp = _run(get_preference(session, _ctx(), GetPreferenceReq(local_version=4)))
    assert resp["status"] == "ok"
    assert resp["version"] == 5
    assert resp["content"] == "# pref\n- foo"
    assert resp["hash"] == sha256_hex("# pref\n- foo")


def test_put_preference_first_write_requires_base_version_zero():
    session = _session_with(_scalar(None))  # no existing row
    with pytest.raises(VangoghError) as exc:
        _run(
            put_preference(
                session,
                _ctx(),
                PutPreferenceReq(content="# new", base_version=3, source_client="claude"),
            )
        )
    assert exc.value.code == "PREF_CONFLICT"
    assert exc.value.details["server_version"] == 0


def test_put_preference_first_write_ok():
    # SELECT 主行 -> None；_record_pref_revision 的 SELECT threshold -> None
    session = _session_with(_scalar(None), _scalar(None))
    resp = _run(
        put_preference(
            session,
            _ctx(),
            PutPreferenceReq(content="# v1", base_version=0, source_client="claude"),
        )
    )
    assert resp["status"] == "ok"
    assert resp["version"] == 1
    assert resp["hash"] == sha256_hex("# v1")
    # 主行 + 1 条 revision
    assert session.add.call_count == 2
    session.commit.assert_awaited()


def test_put_preference_conflict_on_stale_base_version():
    row = _pref_row(7, "# server", 4)
    session = _session_with(_scalar(row))
    with pytest.raises(VangoghError) as exc:
        _run(
            put_preference(
                session,
                _ctx(),
                PutPreferenceReq(content="# mine", base_version=3, source_client="claude"),
            )
        )
    assert exc.value.code == "PREF_CONFLICT"
    assert exc.value.details["server_version"] == 4
    # 不带服务端原文：偏好是个人语料，错误体会进日志；客户端冲突后自己 get_preference
    assert "server_content" not in exc.value.details


def test_put_preference_unchanged_skips_version_bump():
    row = _pref_row(7, "# same", 9)
    session = _session_with(_scalar(row))
    resp = _run(
        put_preference(
            session,
            _ctx(),
            PutPreferenceReq(content="# same", base_version=9, source_client="claude"),
        )
    )
    assert resp["status"] == "unchanged"
    assert resp["version"] == 9
    # 同内容不递增、不落 revision、不 commit
    session.add.assert_not_called()
    session.commit.assert_not_called()


def test_put_preference_same_content_with_stale_base_is_unchanged():
    """首次同步时客户端 base_version=0，两边内容一样不该判冲突。"""
    row = _pref_row(7, "# same", 9)
    session = _session_with(_scalar(row))
    resp = _run(
        put_preference(
            session, _ctx(), PutPreferenceReq(content="# same", base_version=0, source_client="claude")
        )
    )
    assert resp["status"] == "unchanged" and resp["version"] == 9
    session.commit.assert_not_called()


def test_put_preference_too_large_rejected():
    big = "字" * 1001
    session = AsyncMock()
    with pytest.raises(VangoghError) as exc:
        _run(
            put_preference(
                session,
                _ctx(),
                PutPreferenceReq(content=big, base_version=0, source_client="claude"),
            )
        )
    assert exc.value.code == "PREF_TOO_LARGE"
    # 没读 DB
    session.execute.assert_not_called()


def test_put_preference_normal_update_bumps_version():
    row = _pref_row(7, "# old", 4)
    # SELECT 主行 -> row; _record_pref_revision threshold -> None (revisions 不足上限)
    session = _session_with(_scalar(row), _scalar(None))
    resp = _run(
        put_preference(
            session,
            _ctx(),
            PutPreferenceReq(content="# new", base_version=4, source_client="codex"),
        )
    )
    assert resp["status"] == "ok"
    assert resp["version"] == 5
    # 主行原地修改 + 1 条 revision add
    assert session.add.call_count == 1
    assert row.version == 5
    assert row.content == "# new"
    assert row.content_hash == sha256_hex("# new")
    session.commit.assert_awaited()
