"""工作流 contract 的标准引用键：以 code 声明依赖的方法 / 指标。

contract 里其他键（route_rule / required_methods 等中文描述）是写给 LLM 看的，
平台只认这里列出的键做校验、包内一致性检查与影响面反查。写错只告警不拦截——
结构错误（不是 code 数组）除外，那由 ``validate_contract_refs_shape`` 直接 422。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.errors import VangoghError
from vangogh.common.models import MethodDef, MetricDef

CONTRACT_REF_KEYS: dict[str, str] = {
    "depends_on_methods": "method",
    "depends_on_metrics": "metric",
}
KIND_LABELS = {"method": "方法", "metric": "指标"}
_MODELS = {"method": MethodDef, "metric": MetricDef}


def extract_refs(contract: Any) -> dict[str, list[str]]:
    """{kind: [code, ...]}；只取 str 元素、去重保序，形状不对的键当作空。"""
    out: dict[str, list[str]] = {kind: [] for kind in CONTRACT_REF_KEYS.values()}
    if not isinstance(contract, dict):
        return out
    for key, kind in CONTRACT_REF_KEYS.items():
        refs = contract.get(key)
        if isinstance(refs, list):
            out[kind] = list(dict.fromkeys(r for r in refs if isinstance(r, str) and r))
    return out


def validate_contract_refs_shape(payload: dict[str, Any]) -> None:
    """``asset_validation`` 的 workflow 额外校验：标准键若出现必须是 code 字符串数组。"""
    contract = payload.get("contract")
    if not isinstance(contract, dict):
        return
    bad = [
        key
        for key in CONTRACT_REF_KEYS
        if key in contract
        and contract[key] is not None
        and not (
            isinstance(contract[key], list)
            and all(isinstance(r, str) and r for r in contract[key])
        )
    ]
    if bad:
        raise VangoghError(
            "CONTRACT_REF_BAD_SHAPE",
            f"contract.{'/'.join(bad)} 应为资产 code 字符串数组",
            422,
            {"keys": bad},
        )


async def check_contract_refs(session: AsyncSession, contract: Any) -> list[dict[str, str]]:
    """弱校验：引用的 code 不存在或已停用 → warnings（不拦截保存）。"""
    warnings: list[dict[str, str]] = []
    for kind, refs in extract_refs(contract).items():
        if not refs:
            continue
        model = _MODELS[kind]
        enabled = dict(
            (await session.execute(
                select(model.code, model.enabled).where(model.code.in_(refs))
            )).all()
        )
        label = KIND_LABELS[kind]
        for ref in refs:
            if ref not in enabled:
                warnings.append({
                    "code": "CONTRACT_REF_NOT_FOUND", "kind": kind, "ref": ref,
                    "message": f"依赖的{label} {ref} 不存在",
                })
            elif not enabled[ref]:
                warnings.append({
                    "code": "CONTRACT_REF_DISABLED", "kind": kind, "ref": ref,
                    "message": f"依赖的{label} {ref} 已停用",
                })
    return warnings


async def payload_warnings(
    session: AsyncSession, target_kind: str, payload: Any
) -> list[dict[str, str]]:
    """资产保存（后台直写 / 提案 add_revision / apply）共用的弱校验入口：目前只有工作流 contract 引用。

    payload 不带 contract（如只改名的 update）时沿用现状，不重复告警。
    """
    if target_kind == "workflow" and isinstance(payload, dict) and "contract" in payload:
        return await check_contract_refs(session, payload["contract"])
    return []


def refs_not_in_pack(
    workflow_code: str, contract: Any, pack_codes: dict[str, set[str]]
) -> list[dict[str, str]]:
    """compose 包内一致性：工作流依赖的方法 / 指标没一起入包 → warnings。"""
    warnings: list[dict[str, str]] = []
    for kind, refs in extract_refs(contract).items():
        for ref in refs:
            if ref not in pack_codes.get(kind, set()):
                warnings.append({
                    "code": "COMPOSE_REF_NOT_IN_PACK", "kind": kind, "ref": ref,
                    "workflow": workflow_code,
                    "message": f"工作流 {workflow_code} 依赖的{KIND_LABELS[kind]} {ref} 未入包",
                })
    return warnings
