"""异步 SQLAlchemy session 工厂。"""
from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from vangogh.common.config import get_config

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    # 不用 pool_pre_ping —— SQLAlchemy 2.0.x 的 aiomysql 适配层在 pre-ping 时
    # 调用 dbapi_connection.ping() 不传 reconnect，而 aiomysql 0.3+ 把 reconnect
    # 改成了必填参数，会抛 TypeError。改用 pool_recycle 定期回收连接，比 MySQL
    # 的 wait_timeout（默认 28800s）短即可，避免拿到失效连接。
    global _engine
    if _engine is None:
        cfg = get_config()
        _engine = create_async_engine(cfg.platform_mysql.dsn(), pool_recycle=3600)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False：commit 后对象属性不自动失效，
    # 防止在返回响应前访问已 commit 对象时触发 LazyLoad 报错
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(), expire_on_commit=False, class_=AsyncSession
        )
    return _session_factory


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖注入用的异步 session 生成器，请求结束后自动关闭。"""
    factory = get_session_factory()
    async with factory() as session:
        yield session
