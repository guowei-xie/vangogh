"""数据应用 API key 鉴权单测。

覆盖：明文→hash 校验链（key 存在/状态/过期 → app 状态，单次 JOIN 取回）、
X-API-Key 与 Bearer 双头等价、last_used_at 节流更新。凭证层失败一律 401
（不区分原因防探测），app 停用 403。
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from vangogh.common.auth import hash_token
from vangogh.common.errors import ApiKeyInvalid, DataAppDisabled
from vangogh.common.models import DataApp, DataAppApiKey
from vangogh.common.timebase import now_db, now_utc
from vangogh.gateway.external_api.auth import (
    _extract_raw_key,
    authenticate_api_key,
)
from tests.unit.fake_db import FakeResult, FakeSession


def _key_row(**overrides) -> DataAppApiKey:
    defaults = dict(
        id=11,
        app_id=7,
        key_hash=hash_token("dak_abc"),
        key_prefix="dak_abc"[:12],
        status="active",
        expires_at=None,
        # 近期用过 → 命中节流，不触发 update
        # 与 last_used_at 的写入基准一致（DB 时钟，见 common/timebase）——
        # 用 naive UTC 会和 now_db() 差一个时区，节流判定失效、白写一次库。
        last_used_at=now_db(),
    )
    defaults.update(overrides)
    return DataAppApiKey(**defaults)


def _app_row(**overrides) -> DataApp:
    defaults = dict(
        id=7,
        code="bi-report",
        name="BI 报表",
        status="active",
        allow_free_sql=False,
        rate_per_second=None,
        rate_per_minute=None,
    )
    defaults.update(overrides)
    return DataApp(**defaults)


def _session_with(key=None, app=None) -> FakeSession:
    """JOIN 查询单结果：key+app 都给则返回配对行，否则返回空。"""
    pair = [(key, app)] if key is not None and app is not None else []
    return FakeSession([FakeResult(pair)])


async def test_valid_key_returns_ctx():
    session = _session_with(_key_row(), _app_row())
    ctx = await authenticate_api_key(session, "dak_abc")  # type: ignore[arg-type]
    assert ctx.app_id == 7
    assert ctx.app_code == "bi-report"
    assert ctx.key_hash == hash_token("dak_abc")
    assert ctx.key_prefix == "dak_abc"[:12]
    assert ctx.allow_free_sql is False
    # last_used_at 在节流窗口内 → 不应触发 UPDATE/commit
    assert session.committed is False


async def test_unknown_key_401():
    session = _session_with()
    with pytest.raises(ApiKeyInvalid):
        await authenticate_api_key(session, "dak_nope")  # type: ignore[arg-type]


async def test_revoked_key_401():
    session = _session_with(_key_row(status="revoked"), _app_row())
    with pytest.raises(ApiKeyInvalid):
        await authenticate_api_key(session, "dak_abc")  # type: ignore[arg-type]


async def test_expired_key_401():
    # expires_at 是 Python 侧基准（见 common/timebase），判过期走 now_utc。
    expired = now_utc() - timedelta(days=1)
    session = _session_with(_key_row(expires_at=expired), _app_row())
    with pytest.raises(ApiKeyInvalid):
        await authenticate_api_key(session, "dak_abc")  # type: ignore[arg-type]


async def test_disabled_app_403():
    session = _session_with(_key_row(), _app_row(status="disabled"))
    with pytest.raises(DataAppDisabled):
        await authenticate_api_key(session, "dak_abc")  # type: ignore[arg-type]


async def test_stale_last_used_triggers_throttled_update():
    # last_used_at 走 DB 基准，与 _key_row 的 fixture 同一条规则。
    stale = now_db() - timedelta(minutes=5)
    session = _session_with(_key_row(last_used_at=stale), _app_row())
    await authenticate_api_key(session, "dak_abc")  # type: ignore[arg-type]
    assert session.committed is True


def test_extract_key_prefers_x_api_key_header():
    assert _extract_raw_key("dak_x", "Bearer dak_y") == "dak_x"


def test_extract_key_falls_back_to_bearer():
    assert _extract_raw_key(None, "Bearer dak_y") == "dak_y"
    assert _extract_raw_key("  ", "Bearer dak_y") == "dak_y"


def test_extract_key_missing_both_401():
    with pytest.raises(ApiKeyInvalid):
        _extract_raw_key(None, None)
    with pytest.raises(ApiKeyInvalid):
        _extract_raw_key(None, "Basic abc")
