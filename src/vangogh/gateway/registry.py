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
from functools import cache
from typing import Any, Awaitable, Callable

from pydantic import AliasChoices, BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.auth import TokenCtx
from vangogh.common.errors import VangoghError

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
    # MCP 工具性质标注（tools/list 的 annotations）。客户端据此决定是否需要用户确认：
    # 不标的话只能一律按「可能改东西」处理。守门测试要求每个工具都标，新增工具时必须想清楚。
    annotations: ToolAnnotations | None = None
    # 是否出现在模型面前（MCP JSON-RPC 的 tools/list 与 tools/call）。客户端脚本专用的
    # 同步类工具设 False：只走 REST，模型看不到也调不到——它们要么返回几百 KB 的角色包，
    # 要么会改写用户偏好，摆在模型面前只会被误用、白占上下文。
    model_visible: bool = True
    # 每次调用都落到业务库或远程数据源：限流按令牌桶严格计（见 rate_limit.check_rate），
    # 其余工具只读平台库里的小数据，走宽松的分钟上限。标在这里，新增取数工具时一眼看到。
    hits_backend: bool = False

    def input_schema(self) -> dict[str, Any]:
        return _input_schema(self.req_model)


@cache
def _input_schema(req_model: type[BaseModel]) -> dict[str, Any]:
    # 请求模型是静态的，生成一次即可：新协议无状态，客户端每个会话都可能重拉 tools/list。
    # 返回的 dict 被多次复用，调用方只读不改。
    return clean_schema(req_model.model_json_schema())


@dataclass(frozen=True)
class ToolAnnotations:
    """MCP ToolAnnotations。只放客户端会读的四个提示位。"""

    read_only: bool
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False

    def to_dict(self) -> dict[str, bool]:
        out = {"readOnlyHint": self.read_only, "openWorldHint": self.open_world}
        if not self.read_only:
            # 规范：destructive / idempotent 只在非只读时有意义
            out["destructiveHint"] = self.destructive
            out["idempotentHint"] = self.idempotent
        return out


READ_ONLY = ToolAnnotations(read_only=True)


def clean_schema(node: Any) -> Any:
    """去掉 Pydantic 生成的内部痕迹：模型类名 title、字段 title（与字段名重复）。

    title 对模型没有信息量，类名（RunQueryReq 之类）还会把实现细节暴露给客户端。
    ``$defs`` 下的子模型同样处理。``properties`` 里的键是字段名，不能当 title 删。
    """
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k == "title" and isinstance(v, str):
                continue
            if k == "properties" and isinstance(v, dict):
                out[k] = {name: clean_schema(sub) for name, sub in v.items()}
            else:
                out[k] = clean_schema(v)
        return out
    if isinstance(node, list):
        return [clean_schema(x) for x in node]
    return node


def bad_request(td: ToolDef, exc: ValidationError) -> VangoghError:
    """参数校验失败 → BAD_REQUEST。两条通道（REST / JSON-RPC）共用，文案一致。

    message 直接说清哪里错了（多余参数、缺参数、类型不对），并列出可用参数名，
    模型照着改一次就能对；details.errors 保留逐条明细。
    """
    allowed = sorted(
        (f.validation_alias.choices[0] if isinstance(f.validation_alias, AliasChoices) else name)
        for name, f in td.req_model.model_fields.items()
    )
    errors = [
        {"loc": [str(x) for x in err["loc"]], "msg": err["msg"], "type": err["type"]}
        for err in exc.errors()
    ]
    unknown = [e["loc"][0] for e in errors if e["type"] == "extra_forbidden" and e["loc"]]
    missing = [e["loc"][0] for e in errors if e["type"] == "missing" and e["loc"]]
    parts = []
    if unknown:
        parts.append("不认识的参数：" + "、".join(unknown))
    if missing:
        parts.append("缺少必填参数：" + "、".join(missing))
    others = [e for e in errors if e["type"] not in ("extra_forbidden", "missing")]
    if others:
        parts.append("参数不合法：" + "；".join(f"{'.'.join(e['loc'])} {e['msg']}" for e in others[:3]))
    message = f"{td.name} 的参数有误。" + "；".join(parts) + "。可用参数：" + ("、".join(allowed) or "无")
    return VangoghError("BAD_REQUEST", message, 400, {"errors": errors, "allowed_params": allowed})
