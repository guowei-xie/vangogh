"""两个时间基准的显式分界。

库里同时存在两种基准，这不是设计选择而是历史事实：

- **DB 时钟**：30 处 ``server_default=func.now()``（``audit_log.ts`` 与几乎所有
  ``created_at`` / ``updated_at``）由 MySQL 的 ``NOW()`` 写入，取会话时区——生产
  环境是 ``+08:00``。
- **naive UTC**：Python 侧写入的那批列（``expires_at`` / ``revoked_at`` /
  ``merged_at`` / ``ever_released_at`` / lark oauth state 的过期时间）落库前做
  ``datetime.now(UTC).replace(tzinfo=None)``。

两边各自内部一致，出错只发生在**边界**——拿一个基准的「现在」去比另一个基准写的
列，就会稳定偏一个时区。这类错不会崩、不会报警，只是数字静静地不对：分析看板的
``pulse`` 卡曾因此在整个工作日里看不到当天的调用（上界永远落后 8 小时）。

所以这里刻意**不提供**一个含糊的 ``now()``。调用方必须说清自己在跟哪一类列比较：

===============================  ==========================================
要比较 / 写入的列是谁写的        用哪个
===============================  ==========================================
``server_default=func.now()``    :func:`now_db`
Python 侧（见上面第二类）        :func:`now_utc`
===============================  ==========================================

「使用时间」那一族列是特例：由 Python 写，但语义上必须与 DB 基准对齐，所以用
:func:`now_db`——

- ``tokens.last_used_at`` / ``tokens.first_used_at`` / ``data_app_api_keys.last_used_at``
  要与 ``audit_log.ts`` 对得上（「最近一次调用」「首次调用」要能和审计行对得上）；
- ``admin_tokens.last_used_at`` / ``admin_users.last_login_at`` 要与同表的
  ``created_at``（``server_default=func.now()``）对得上——令牌不可能在签发之前被
  使用，混基准会写出 ``last_used_at < created_at`` 的倒挂。

哪些模块被结构闸门盯着（不许自己造「现在」），见
``tests/unit/test_timebase_contract.py`` 的 ``GUARDED``。
"""
from __future__ import annotations

from datetime import UTC, datetime


def now_utc() -> datetime:
    """naive UTC 的「现在」。

    用于与 **Python 侧写入**的列比较，典型是 ``expires_at``：它由
    ``now_utc() + timedelta(...)`` 算出来，判过期时必须用同一基准，否则 token 会
    提前或延后一个时区失效。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def utc_iso(ts: datetime | None) -> str | None:
    """naive UTC 列 → 带 ``Z`` 的 ISO 串，供接口返回。

    不带时区标记的话，前端会把它当本地时间，稳定早一个时区。
    """
    if ts is None:
        return None
    if ts.tzinfo is not None:
        ts = ts.astimezone(UTC).replace(tzinfo=None)
    return ts.isoformat() + "Z"


def db_to_utc(ts: datetime) -> datetime:
    """DB 基准的 naive 时间 → naive UTC，用于拿时间窗去筛 Python 侧写入的列。"""
    return ts.astimezone(UTC).replace(tzinfo=None)


def db_utc_offset_seconds() -> int:
    """DB 基准相对 UTC 的偏移秒数，用于在 SQL 里把 naive UTC 列折算到 DB 基准。"""
    offset = datetime.now().astimezone().utcoffset()
    return int(offset.total_seconds()) if offset is not None else 0


def now_db() -> datetime:
    """与 ``func.now()`` 同基准的「现在」（进程所在时区）。

    用于与 **DB 写入**的列比较或对齐：``audit_log.ts``、各表 ``created_at``，以及
    ``last_used_at`` / ``first_used_at`` / ``last_login_at``。

    前提是**应用进程与 MySQL 会话处在同一时区**。生产上两者都是 ``+08:00``；中国
    不实行夏令时，因此偏移固定。换到有 DST 或跨时区部署的环境，这个前提要重新
    审视——那时正确的做法是把基准统一到 UTC（连接层 ``SET time_zone='+00:00'`` +
    一次性折算全部 ``server_default`` 列），而不是在这里继续贴补丁。
    """
    return datetime.now()
