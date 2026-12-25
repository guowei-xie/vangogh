"""资产 payload 通用校验。

提供给 gateway / admin 两侧共用，避免 gateway 反向依赖 admin.services。
只覆盖 7 类资产（见 ``ASSET_REQUIRED_FIELDS``）；``role_pack_version`` 的 ComposeVersionReq 校验仍在 admin 侧
（gateway 不需要该路径）。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vangogh.common.contract_refs import validate_contract_refs_shape
from vangogh.common.errors import VangoghError
from vangogh.common.template_render import TYPE_MAP, _check_type, lint_template

# 与 admin/services/change_proposal_svc._ASSET_SPEC.required 保持一致；
# 这里只保存"字段名"，不引用 SQLAlchemy 模型，gateway 也可安全 import。
ASSET_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "metric": ("name", "definition"),
    "method": ("name", "description"),
    "sql_template": ("name", "sql"),
    "system_prompt": ("name", "content"),
    "workflow": ("name", "workflow_md"),
    "table_doc": ("table_name", "description"),
    "system_agent": ("name", "version", "content_md"),
}

# 全部受支持的资产 target_kind（不含 role_pack_version；后者由 admin 单独走 ComposeVersionReq）
ASSET_KINDS = tuple(ASSET_REQUIRED_FIELDS.keys())

# 字段类型规格：与 admin/schemas.py 的各 *Req 模型保持一致。
# 只校验"出现且非 None"的字段；None 视为未提供（可空字段由 apply 时落默认值）。
# 目的：在 add_revision / apply 入口尽早拦截类型错误（如 method.script_recommended_deps
# 传成数组），避免错误 payload 存进 revision、到 apply 才在 compute_*_hash 的 str.join
# 或 ORM 写库处炸成无法定位的裸 500。
ASSET_FIELD_TYPES: dict[str, dict[str, type | tuple[type, ...]]] = {
    "metric": {
        "code": str, "name": str, "definition": str,
        "unit": str, "drilldown_dims": list,
        "description": str,
    },
    "method": {
        "code": str, "name": str, "description": str,
        "script_example": str, "script_recommended_deps": str,
        "params_schema": list,
    },
    "sql_template": {
        "code": str, "name": str, "sql": str,
        "params_schema": list, "owner": str,
        "description": str,
    },
    "system_prompt": {
        "code": str, "name": str, "content": str,
        "description": str,
    },
    "workflow": {
        "code": str, "name": str, "workflow_md": str, "contract": dict,
        "description": str,
    },
    "table_doc": {
        "table_name": str, "description": str, "schema_name": str,
        "sensitivity": str, "columns_json": list,
    },
    "system_agent": {
        "name": str, "version": str, "content_md": str, "change_summary": str,
    },
}

# payload 允许出现的字段全集（含 key 字段 + required + optional）。
# 与其再单独维护一份白名单，直接派生自 ASSET_FIELD_TYPES——后者本就是字段全集 + 类型谱。
# 用于 validate_asset_payload 的 unknown-field 拒绝；改一处即可同步。
ASSET_ALLOWED_FIELDS: dict[str, frozenset[str]] = {
    kind: frozenset(spec.keys()) for kind, spec in ASSET_FIELD_TYPES.items()
}


def _type_name(expected: type | tuple[type, ...]) -> str:
    if isinstance(expected, tuple):
        return " | ".join(t.__name__ for t in expected)
    return expected.__name__


def validate_asset_payload(target_kind: str, payload: dict[str, Any]) -> None:
    """对 6 类资产做必填字段 + 字段类型检查。命中失败抛 VangoghError(422)。

    role_pack_version 与未支持的 kind 由调用方决定如何兜底，本函数不处理。
    """
    if not isinstance(payload, dict):
        raise VangoghError("CP_BAD_PAYLOAD", "payload 必须是对象", 422)
    required = ASSET_REQUIRED_FIELDS.get(target_kind)
    if required is None:
        raise VangoghError("CP_BAD_KIND", f"target_kind={target_kind!r} 不支持", 422)
    # 未知字段拒绝放在 missing 之前：typo (foo 误填) 优先报 unknown 而不是
    # "缺 foo_correct"，避免误导。silent drop 是历史脏角。
    # .get() fail-closed：万一 ASSET_REQUIRED_FIELDS 与 ASSET_FIELD_TYPES 漂移，
    # 这里得到空 frozenset → 全部字段被判 unknown，比抛 KeyError 安全。
    allowed = ASSET_ALLOWED_FIELDS.get(target_kind, frozenset())
    unknown = sorted(k for k in payload if k not in allowed)
    if unknown:
        raise VangoghError(
            "CP_PAYLOAD_UNKNOWN_FIELD",
            f"payload 含未识别字段: {','.join(unknown)}",
            422,
            {"unknown": unknown, "target_kind": target_kind},
        )
    missing = [f for f in required if not payload.get(f)]
    if missing:
        raise VangoghError(
            "CP_PAYLOAD_MISSING_FIELD",
            f"payload 缺字段: {','.join(missing)}",
            422,
            {"missing": missing, "target_kind": target_kind},
        )
    # bool 是 int 子类，但本表无 int 字段；str 字段不接受 bool，isinstance 自然拦下。
    type_spec = ASSET_FIELD_TYPES.get(target_kind, {})
    invalid: list[dict[str, str]] = []
    for field, expected in type_spec.items():
        if field not in payload:
            continue
        value = payload[field]
        if value is None:
            continue
        if not isinstance(value, expected) or isinstance(value, bool):
            invalid.append(
                {
                    "field": field,
                    "expected": _type_name(expected),
                    "got": type(value).__name__,
                }
            )
    if invalid:
        detail = "；".join(
            f"{b['field']} 应为 {b['expected']}，实际 {b['got']}" for b in invalid
        )
        raise VangoghError(
            "CP_PAYLOAD_INVALID_TYPE",
            f"payload 字段类型不符: {detail}",
            422,
            {"invalid": invalid, "target_kind": target_kind},
        )
    for extra in ASSET_EXTRA_VALIDATORS.get(target_kind, ()):
        extra(payload)

# params_schema 元素级校验 -------------------------------------------------
# 顶层 isinstance(list) 之外还要下钻：这份 schema 现在承担了安全职责
# （type 决定类型校验、identifier/enum 决定标识符白名单），元素写错会让渲染层的
# 防护静默失效——例如 type 拼错成 "arrray" 会让数组参数走到字符串分支。

_PARAMS_SCHEMA_ALLOWED_KEYS = frozenset(
    {
        "name", "type", "required", "description", "default",
        "items_type", "min_items", "max_items",
        # 标识符（列名）位置参数的白名单声明。identifier 为 True 时该参数的取值
        # 会被当列名直接拼进 SQL，必须靠 enum 或角色 ACL 派生的列宇宙约束。
        "identifier", "enum",
    }
)


def _schema_entry_error(
    where: str, idx: int, name: Any, msg: str, *, code: str = "CP_PAYLOAD_INVALID_TYPE",
    **extra: Any,
) -> VangoghError:
    """params_schema 元素级报错的统一构造。

    每条 raise 都要带 index + name 才能让运营在后台定位到具体那一行，
    抽出来避免 9 处各写一遍 422 与 details。
    """
    details: dict[str, Any] = {"index": idx, "name": name, **extra}
    return VangoghError(code, f"{where}{msg}", 422, details)


def validate_params_schema(payload: dict[str, Any]) -> None:
    """校验 params_schema 的每个元素。适用范围由 ASSET_EXTRA_VALIDATORS 分派。"""
    schema = payload.get("params_schema")
    if schema is None:
        return
    if not isinstance(schema, list):
        # 顶层类型已由 validate_asset_payload 拦，这里只是 fail-closed
        raise VangoghError("CP_PAYLOAD_INVALID_TYPE", "params_schema 应为数组", 422)

    seen: set[str] = set()
    for idx, entry in enumerate(schema):
        where = f"params_schema[{idx}]"
        if not isinstance(entry, dict):
            raise VangoghError(
                "CP_PAYLOAD_INVALID_TYPE", f"{where} 应为对象", 422, {"index": idx}
            )
        unknown = sorted(set(entry) - _PARAMS_SCHEMA_ALLOWED_KEYS)
        if unknown:
            raise _schema_entry_error(
                where, idx, entry.get("name"), f" 含未识别字段: {','.join(unknown)}",
                code="CP_PAYLOAD_UNKNOWN_FIELD", unknown=unknown,
            )
        name = entry.get("name")
        if not name or not isinstance(name, str):
            raise _schema_entry_error(
                where, idx, name, ".name 必填且须为字符串",
                code="CP_PAYLOAD_MISSING_FIELD",
            )
        if name in seen:
            raise _schema_entry_error(where, idx, name, f".name 重复: {name}")
        seen.add(name)

        # type 与 items_type 判据完全相同（须是 str 且在 TYPE_MAP 词汇表内），合成一次循环
        for key, required in (("type", True), ("items_type", False)):
            value = entry.get(key, "string" if required else None)
            if value is None:
                continue
            if not isinstance(value, str) or value.lower() not in TYPE_MAP:
                raise _schema_entry_error(
                    where, idx, name,
                    f".{key}={value!r} 不支持，可选: {','.join(sorted(TYPE_MAP))}",
                )
        ptype = str(entry.get("type", "string"))

        for boolean_key in ("required", "identifier"):
            if boolean_key in entry and not isinstance(entry[boolean_key], bool):
                raise _schema_entry_error(where, idx, name, f".{boolean_key} 应为布尔值")
        enum = entry.get("enum")
        if enum is not None and (
            not isinstance(enum, list) or not all(isinstance(x, str) for x in enum)
        ):
            raise _schema_entry_error(where, idx, name, ".enum 应为字符串数组")
        default = entry.get("default")
        if enum and default is not None:
            # 默认值不在可选值里：调用方不传这个参数时就会被运行时的可选值校验拒掉
            outside = [d for d in (default if isinstance(default, list) else [default]) if str(d) not in enum]
            if outside:
                raise _schema_entry_error(where, idx, name, f".default={outside[0]!r} 不在 .enum 可选值内")
        for int_key in ("min_items", "max_items"):
            if int_key in entry and (
                not isinstance(entry[int_key], int) or isinstance(entry[int_key], bool)
            ):
                raise _schema_entry_error(where, idx, name, f".{int_key} 应为整数")
        if entry.get("default") is not None:
            # 复用渲染层的类型判定，别在这里另写一份：TYPE_MAP 里 bool 有 bool/boolean
            # 两个别名（int 有 int/integer，等等），自己写 `if ptype == "boolean"` 只会
            # 覆盖一半别名——同一份 schema 词汇表在入库这关认一半，正是
            # test_param_validation_parity 要防的那种分叉。
            try:
                _check_type(
                    entry["default"], TYPE_MAP[ptype.lower()], ptype, name, "<params_schema>"
                )
            except VangoghError as exc:
                raise _schema_entry_error(
                    where, idx, name, f".default 与 type={ptype} 不符：{exc.message}"
                ) from exc


def validate_sql_template_render_safety(payload: dict[str, Any]) -> None:
    """对 sql_template.sql 跑渲染层静态检查，把不安全模板拦在提案入库期。

    不等运行期才发现的理由很实在：现网 4 个模板正是"作者写了 Jinja2、apply 时没人
    检查、上线三个月无人能用"。入库期这道闸门让同类问题在运营点「保存」时就报出来。
    """
    sql = payload.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        return
    lint_template(
        sql,
        payload.get("params_schema") or [],
        template_code=str(payload.get("code") or payload.get("name") or "<new>"),
    )


# 按 kind 分派的额外校验器。沿用本文件既有的"按 kind 查表"惯例
# （ASSET_REQUIRED_FIELDS / ASSET_FIELD_TYPES / ASSET_ALLOWED_FIELDS），
# 而不是在通用函数尾部叠 `if target_kind == ...`：第二、第三个特例会照抄那个 if，
# 最终变成一个通用函数尾巴上挂四个分支、且分派方式各不相同。
ASSET_EXTRA_VALIDATORS: dict[str, tuple[Callable[[dict[str, Any]], None], ...]] = {
    "method": (validate_params_schema,),
    "sql_template": (validate_params_schema, validate_sql_template_render_safety),
    "workflow": (validate_contract_refs_shape,),
}

# 上面校验器需要成组读取的字段：部分更新（后台 PATCH）只改其中之一时，
# 要拿行上的现值补齐再校验——只改 sql 不能拿空 params_schema 去 lint，
# 只改 params_schema 也不能因为缺 sql 就跳过渲染安全检查。
ASSET_COUPLED_FIELDS: dict[str, frozenset[str]] = {
    "sql_template": frozenset({"sql", "params_schema"}),
}
