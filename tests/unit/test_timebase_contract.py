"""时间基准的结构闸门：碰 DB 写入列的模块不许自己造「现在」。

库里有两个时间基准（见 ``vangogh.common.timebase``）。这类错不会崩、不会报警，
只是数字静静地不对：``pulse`` 卡曾因此在整个工作日看不到当天调用，
``first_used_at`` 曾因此比 ``last_used_at`` 还晚。靠"记得选对"是靠不住的，所以这里
把它变成结构约束——**在下列模块里，取「现在」只能走 timebase**，逼调用方在
``now_db`` 与 ``now_utc`` 之间显式做一次选择。

只覆盖已经收敛过的模块。其余 Python 侧调用点（``expires_at`` / ``revoked_at`` /
``merged_at`` …）仍直接用 ``datetime.now(UTC)``：它们只与同基准的自己比较，内部
一致，收敛它们要连 30 处 ``server_default`` 列一起重新定基，是另一件事。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[2] / "src" / "vangogh"

# 这些模块要么按 audit_log.ts 取数（analytics），要么写 last_used_at /
# first_used_at / last_login_at（三个 auth）——都必须与 DB 时钟对齐，是踩过坑的地方。
#
# admin/auth.py 是补进来的：最初只收敛了网关侧，这个文件里同一个 naive UTC 的 now
# 同时供 expires_at 判过期与 admin_tokens.last_used_at / admin_users.last_login_at
# 写入，同一个 bug 在第三处重演了一次而闸门没拦住——因为当时清单是按模块手写的，
# 漏了它。
GUARDED = [
    *sorted((_SRC / "admin" / "services" / "analytics").glob("*.py")),
    _SRC / "admin" / "auth.py",
    _SRC / "common" / "auth.py",
    _SRC / "gateway" / "external_api" / "auth.py",
]


_NOW_ATTRS = {"now", "utcnow", "today"}
_TIME_MODULES = {"datetime", "date", "dt"}


def _direct_now_calls(tree: ast.AST) -> list[str]:
    """找出 ``datetime.now(...)`` / ``datetime.utcnow()`` 这类直接取现在的调用。

    用 ``ast.unparse`` 把被调用者拍平成点号串再看末两段，``datetime.now`` /
    ``datetime.datetime.now`` / ``dt.now`` 就都落在同一条判断里，不必按 ``ast.Name``
    与 ``ast.Attribute`` 分支手工取名。
    """
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        parts = ast.unparse(node.func).split(".")
        if (
            len(parts) >= 2
            and parts[-1] in _NOW_ATTRS
            and parts[-2] in _TIME_MODULES
        ):
            found.append(f"{parts[-2]}.{parts[-1]}() @ line {node.lineno}")
    return found


@pytest.mark.parametrize("path", GUARDED, ids=lambda p: p.name)
def test_guarded_modules_take_now_from_timebase(path: Path):
    """守卫模块里不许出现裸的 datetime.now()——必须经 timebase 显式选基准。"""
    assert path.exists(), f"守卫清单里的文件不存在，改过目录结构？{path}"
    hits = _direct_now_calls(ast.parse(path.read_text(encoding="utf-8")))
    assert not hits, (
        f"{path.relative_to(_SRC.parent)} 里直接取了「现在」：{hits}。\n"
        "这类模块要与 DB 写入的列（audit_log.ts / last_used_at / first_used_at）"
        "对齐，请改用 vangogh.common.timebase.now_db()；\n"
        "若确实是在跟 Python 侧写的列（如 expires_at）比较，用 now_utc()，"
        "并在调用处写清理由。"
    )


def test_timebase_offers_both_bases_and_they_are_distinguishable():
    """timebase 必须同时提供两个基准，且不是同一个函数的别名。

    只提供一个含糊的 ``now()`` 正是这个 bug 的土壤——调用方无从选择，也就无从
    在 review 里被看出选错。
    """
    from vangogh.common import timebase

    assert callable(timebase.now_db)
    assert callable(timebase.now_utc)
    assert timebase.now_db is not timebase.now_utc
    # 两者都是 naive（库里的列都是 naive DATETIME，混入 aware 会直接抛比较错）
    assert timebase.now_db().tzinfo is None
    assert timebase.now_utc().tzinfo is None


def test_utc_iso_and_db_to_utc_are_consistent_across_timezones(monkeypatch: pytest.MonkeyPatch):
    """naive UTC 列返回时必须带 Z；DB 基准的时间窗要先折算才能去筛它。"""
    import time
    from datetime import datetime

    from vangogh.common.timebase import db_to_utc, utc_iso

    monkeypatch.setenv("TZ", "Asia/Shanghai")
    time.tzset()
    try:
        utc = db_to_utc(datetime(2026, 12, 25, 1, 30))
        assert utc == datetime(2026, 12, 24, 17, 30)
        assert utc_iso(utc) == "2026-12-24T17:30:00Z"
        assert utc_iso(None) is None
    finally:
        monkeypatch.undo()
        time.tzset()


def test_utc_columns_leave_the_api_with_a_timezone_marker():
    """schema 里的 naive UTC 列序列化后要带 Z；已带时区的值不能重复标记。"""
    from datetime import UTC, datetime

    from vangogh.admin.schemas import CreateDataAppKeyResp

    for value in (datetime(2026, 12, 25, 10, 0), datetime(2026, 12, 25, 10, 0, tzinfo=UTC)):
        resp = CreateDataAppKeyResp(api_key="k", key_id=1, key_prefix="p", expires_at=value)
        assert resp.model_dump(mode="json")["expires_at"] == "2026-12-25T10:00:00Z"
    never = CreateDataAppKeyResp(api_key="k", key_id=1, key_prefix="p", expires_at=None)
    assert never.model_dump(mode="json")["expires_at"] is None
