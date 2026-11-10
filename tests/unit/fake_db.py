"""共享的假 AsyncSession 脚手架（功能并集版）。

data_app 系列单测共用：execute 按预设顺序弹出结果、add/delete 捕获、
commit 打标、refresh 模拟回填自增主键。不模拟 SQL 语义——结果由测试
按调用顺序预排。
"""
from __future__ import annotations


class FakeResult:
    """同时充当 scalars 结果与 Row 结果：items 里放 ORM 实例或 (A, B) 元组。"""

    def __init__(self, items=()):
        self._items = list(items)

    def scalars(self):
        return self

    def all(self):
        return list(self._items)

    def first(self):
        return self._items[0] if self._items else None

    def scalar_one_or_none(self):
        return self._items[0] if self._items else None


class FakeSession:
    def __init__(self, results=()):
        self._results = list(results)
        self.statements: list = []
        self.added: list = []
        self.deleted: list = []
        self.committed = False
        self.rolled_back = False

    async def execute(self, stmt):
        self.statements.append(stmt)
        return self._results.pop(0) if self._results else FakeResult()

    def add(self, row):
        self.added.append(row)

    def add_all(self, rows):
        self.added.extend(rows)

    async def delete(self, row):
        self.deleted.append(row)

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True

    def expunge(self, row):
        pass

    async def refresh(self, row):
        # 模拟 DB 回填自增主键
        if getattr(row, "id", None) is None:
            row.id = 101


class FakeSessionFactory:
    """模拟 get_session_factory()() 的 async with 协议，返回固定的 FakeSession。"""

    def __init__(self, session: FakeSession):
        self._session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *args):
        return False
