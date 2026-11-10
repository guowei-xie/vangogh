"""内容资产 content_hash 计算。

规则：dict 字段顺序无关；list 顺序敏感（drilldown_dims / params_schema 视为序列）；
None 与缺省统一为空串/空列表，避免误判。

**description 字段不入 hash**（除 method 外）：metric / sql_template / system_prompt /
workflow 的 description 是 0024 新加的非语义元信息（仅供 agent prompt / 后台盘点展示），
入 hash 会让所有现有 role_pack_version 在升级当天被打 stale 标，运营被迫批量重 compose。
代价：编辑 description 不会触发 impact_svc 的 stale 提示；旧 manifest 里的 description
要等到角色包下次 compose 才会刷新。如果未来 description 升格为语义字段（参与路由判断、
出现在工具描述里被 LLM 依赖），再把它纳入 hash。method.description 入 hash 是历史原因
（它是 method 的必填语义内容，非元信息），保持不变。
"""
from __future__ import annotations

from typing import Any, Literal

from vangogh.common.hashing import canonical_json, sha256_hex
from vangogh.common.models import (
    MethodDef,
    MetricDef,
    SqlTemplate,
    SystemPromptDef,
    WorkflowDef,
)

AssetKind = Literal[
    "metric", "method", "sql_template", "system_prompt", "workflow"
]


def compute_metric_hash(
    *, name: str, definition: str, unit: str | None, drilldown_dims: list[str] | None
) -> str:
    payload = "|".join(
        [
            name or "",
            definition or "",
            unit or "",
            canonical_json(drilldown_dims or []),
        ]
    )
    return sha256_hex(payload)


def compute_method_hash(
    *,
    name: str,
    description: str,
    script_example: str | None = None,
    script_recommended_deps: str | None = None,
    params_schema: list[dict[str, Any]] | None = None,
) -> str:
    payload = "|".join(
        [
            name or "",
            description or "",
            script_example or "",
            script_recommended_deps or "",
            canonical_json(params_schema or []),
        ]
    )
    return sha256_hex(payload)


def compute_sql_template_hash(
    *,
    name: str,
    sql: str,
    params_schema: list[dict[str, Any]] | None,
    owner: str | None,
) -> str:
    payload = "|".join(
        [
            name or "",
            sql or "",
            canonical_json(params_schema or []),
            owner or "",
        ]
    )
    return sha256_hex(payload)


def compute_system_prompt_hash(*, name: str, content: str) -> str:
    payload = "|".join([name or "", content or ""])
    return sha256_hex(payload)


def compute_workflow_hash(
    *, name: str, workflow_md: str, contract: dict[str, Any] | None
) -> str:
    payload = "|".join([name or "", workflow_md or "", canonical_json(contract or {})])
    return sha256_hex(payload)


def hash_for(row: Any) -> str:
    if isinstance(row, MetricDef):
        return compute_metric_hash(
            name=row.name,
            definition=row.definition,
            unit=row.unit,
            drilldown_dims=row.drilldown_dims,
        )
    if isinstance(row, MethodDef):
        return compute_method_hash(
            name=row.name,
            description=row.description,
            script_example=row.script_example,
            script_recommended_deps=row.script_recommended_deps,
            params_schema=row.params_schema,
        )
    if isinstance(row, SqlTemplate):
        return compute_sql_template_hash(
            name=row.name,
            sql=row.sql,
            params_schema=row.params_schema,
            owner=row.owner,
        )
    if isinstance(row, SystemPromptDef):
        return compute_system_prompt_hash(name=row.name, content=row.content)
    if isinstance(row, WorkflowDef):
        return compute_workflow_hash(
            name=row.name, workflow_md=row.workflow_md, contract=row.contract
        )
    raise TypeError(f"unsupported asset row: {type(row).__name__}")
