"""Tool registry 的**类型层**：``ToolDef`` 与 handler 签名。

工具的**全清单**（``_DEFS`` / ``TOOL_REGISTRY``）不在这里，而在 ``mcp_handlers.py``
——它与 handler 实现同文件，避免本模块反向 import handler 造成循环依赖。找某个工具
注册在哪，去 ``mcp_handlers.py`` 的 ``_DEFS``。

REST transport（POST /mcp/v1/{tool}）和 MCP JSON-RPC transport（POST /mcp/v1，
方法 tools/list / tools/call）都从同一份 ``TOOL_REGISTRY`` 派生，schema 和描述永不漂移。

`input_schema` 由 Pydantic 模型的 `model_json_schema()` 自动生成，因此 handler
新增字段时无需手动同步任何 schema 文档。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.auth import TokenCtx

ToolHandler = Callable[[AsyncSession, TokenCtx, BaseModel], Awaitable[Any]]


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    req_model: type[BaseModel]
    handler: ToolHandler
    # handler 自己写审计（带 tables / rows_returned / payload_hash 等它才知道的
    # 字段）。声明放在注册表里，是为了让新增工具的人在写 ToolDef 那几行时就看到
    # 它——放到别的模块维护一份名单，漏改的结果是同一次调用落两条审计、
    # 调用量与成功率口径静默翻倍。
    self_audited: bool = False

    def input_schema(self) -> dict[str, Any]:
        return self.req_model.model_json_schema()
