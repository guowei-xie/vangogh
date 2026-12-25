"""工具清单的守门测试（#34）：模型只看 tools/list 和握手说明就要知道何时用哪个工具、
参数怎么填、出错了怎么改。说明写得太短、参数没说明、漏标只读/写入，都不会报错，
只会让模型乱用或客户端一律弹确认，所以在这里设门槛。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from vangogh.common import errors as errors_mod
from vangogh.common.errors import FIX_BY, SqlParseFailed, VangoghError
from vangogh.common.sql_guard import RoleACL, validate_sql
from vangogh.gateway.instructions import ROLE_CODE_BRIEF, ROLE_CODE_RULE, server_instructions
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY
from vangogh.gateway.registry import bad_request

REPO = Path(__file__).resolve().parents[2]

# 只读工具清单：新增工具时要显式决定放不放进来
READ_ONLY_TOOLS = {
    "list_role_packs", "get_role_pack", "list_tables", "check_role_reachability",
    "describe_table", "run_template_sql", "run_query", "get_system_agent", "get_preference",
    "get_usage_digest",
}

# 模型（MCP JSON-RPC）能看到的工具：只留取数分析要用的这几个（#17）。
# 脚本专用的同步类工具只走 REST；运营工具已从网关下线，统一走运营后台（#16）。
MODEL_VISIBLE_TOOLS = {
    "list_role_packs", "list_tables", "describe_table", "run_template_sql", "run_query",
    "check_role_reachability", "submit_feedback",
}
REMOVED_OPS_TOOLS = {
    "list_pending_change_proposals", "get_change_proposal", "submit_change_proposal_revision",
    "list_feedback_materials", "get_feedback_material", "propose_from_feedback_material",
    "archive_feedback_material",
}


def _walk_props(schema: dict):
    yield from (schema.get("properties") or {}).items()
    for sub in (schema.get("$defs") or {}).values():
        yield from _walk_props(sub)


@pytest.mark.parametrize("name", sorted(TOOL_REGISTRY))
def test_tool_description_is_substantial(name: str) -> None:
    assert len(TOOL_REGISTRY[name].description) >= 60, f"{name} 的说明太短，写清用途、何时用、返回什么"


@pytest.mark.parametrize("name", sorted(TOOL_REGISTRY))
def test_every_param_is_described(name: str) -> None:
    schema = TOOL_REGISTRY[name].input_schema()
    for param, prop in _walk_props(schema):
        assert len(prop.get("description") or "") >= 8, f"{name}.{param} 缺参数说明"


@pytest.mark.parametrize("name", sorted(TOOL_REGISTRY))
def test_schema_is_strict_and_has_no_internal_names(name: str) -> None:
    schema = TOOL_REGISTRY[name].input_schema()
    assert schema.get("additionalProperties") is False, f"{name} 要拒绝不认识的参数"
    assert '"title"' not in json.dumps(schema), f"{name} 的 schema 里还有 Pydantic 生成的 title"
    assert "Req" not in json.dumps(schema), f"{name} 的 schema 暴露了内部类名"


@pytest.mark.parametrize("name", sorted(TOOL_REGISTRY))
def test_annotations_match_read_write_nature(name: str) -> None:
    ann = TOOL_REGISTRY[name].annotations
    assert ann is not None, f"{name} 没有性质标注"
    assert ann.read_only == (name in READ_ONLY_TOOLS), f"{name} 的只读标注与清单不一致"


def test_submit_feedback_is_idempotent_write() -> None:
    d = TOOL_REGISTRY["submit_feedback"].annotations.to_dict()
    assert d == {"readOnlyHint": False, "openWorldHint": False,
                 "destructiveHint": False, "idempotentHint": True}


def test_role_code_param_uses_brief_pointer() -> None:
    """完整规则只在服务说明里写一处，参数说明用短句指回去，不在 tools/list 里重复。"""
    for name, td in TOOL_REGISTRY.items():
        props = td.input_schema().get("properties", {})
        if "role_code" in props:
            assert props["role_code"]["description"] == ROLE_CODE_BRIEF, name


def test_instructions_length_and_rule() -> None:
    text = server_instructions()
    assert 600 <= len(text) <= 1600, len(text)
    assert ROLE_CODE_RULE in text
    for tool in ("list_tables", "describe_table", "run_template_sql", "run_query"):
        assert tool in text and tool in TOOL_REGISTRY
    assert "fix_by" in text


@pytest.mark.parametrize("path", [
    "plugins/claude-code/vangogh/commands/ask.md",
    "plugins/codex/vangogh/skills/vangogh-ask/SKILL.md",
])
def test_client_role_rule_is_the_same_sentence(path: str) -> None:
    text = (REPO / path).read_text(encoding="utf-8")
    joined = re.sub(r'"\s*\n\s*"', "", text)
    assert ROLE_CODE_RULE in joined, f"{path} 的角色规则与网关不一致"


def test_session_start_no_longer_repeats_the_role_rule() -> None:
    """会话启动只注入一句常驻说明：角色规则已在服务说明里，每个会话再注入一遍是白占上下文。"""
    text = (REPO / "plugins/claude-code/vangogh/hooks/session-start.sh").read_text(encoding="utf-8")
    assert "只有一个角色时一律用它" not in text


# ---------------- 参数校验 ----------------

def _validate(tool: str, args: dict):
    td = TOOL_REGISTRY[tool]
    return td.req_model.model_validate(args)


def test_unknown_param_rejected_with_allowed_list() -> None:
    td = TOOL_REGISTRY["run_query"]
    with pytest.raises(ValidationError) as exc:
        _validate("run_query", {"role_code": "r", "sql": "SELECT 1", "limit": 10})
    err = bad_request(td, exc.value)
    assert err.code == "BAD_REQUEST"
    assert "不认识的参数：limit" in err.message
    assert err.details["allowed_params"] == ["role_code", "sql"]
    assert err.to_dict()["fix_by"] == "model"


def test_missing_param_named() -> None:
    td = TOOL_REGISTRY["describe_table"]
    with pytest.raises(ValidationError) as exc:
        _validate("describe_table", {"role_code": "r"})
    err = bad_request(td, exc.value)
    assert "缺少必填参数：table" in err.message


def test_describe_table_still_accepts_table_name() -> None:
    assert _validate("describe_table", {"role_code": "r", "table_name": "t"}).table == "t"
    assert _validate("describe_table", {"role_code": "r", "table": "t"}).table == "t"


def test_submit_feedback_tolerates_ops_notes_from_staging_file() -> None:
    req = _validate("submit_feedback", {
        "role_code": "r", "batch_id": "b", "session_scenario": "s", "expected_outcome": "o",
        "candidates": [], "ops_notes": "给运营",
    })
    assert req.batch_id == "b"
    required = TOOL_REGISTRY["submit_feedback"].input_schema()["required"]
    assert {"session_scenario", "expected_outcome", "candidates"} <= set(required)


def test_model_visible_tools_are_exactly_the_analysis_set() -> None:
    visible = {n for n, td in TOOL_REGISTRY.items() if td.model_visible}
    assert visible == MODEL_VISIBLE_TOOLS


def test_ops_tools_are_removed_from_gateway() -> None:
    assert not (REMOVED_OPS_TOOLS & set(TOOL_REGISTRY))


def test_visible_tools_do_not_point_models_at_hidden_tools() -> None:
    hidden = {n for n, td in TOOL_REGISTRY.items() if not td.model_visible}
    for name in MODEL_VISIBLE_TOOLS:
        desc = TOOL_REGISTRY[name].description
        assert not [h for h in hidden if h in desc], f"{name} 的说明让模型去调一个它看不到的工具"
    text = server_instructions()
    assert not [h for h in hidden | REMOVED_OPS_TOOLS if h in text]


# ---------------- 报错质量 ----------------

def test_every_gateway_error_class_has_fix_by() -> None:
    admin_only = {"API_KEY_INVALID", "DATA_APP_DISABLED", "FREE_SQL_DISABLED", "PERMISSION_DENIED",
                  "ADMIN_USER_DISABLED", "SCOPE_DENIED"}
    for obj in vars(errors_mod).values():
        if isinstance(obj, type) and issubclass(obj, VangoghError) and obj is not VangoghError:
            src = Path(errors_mod.__file__).read_text(encoding="utf-8")
            pattern = r"class " + obj.__name__ + r"\(VangoghError\):.*?super\(\).__init__\(\s*\"([A-Z_]+)\""
            m = re.search(pattern, src, re.S)
            if m and m.group(1) not in admin_only:
                assert m.group(1) in FIX_BY, f"{m.group(1)} 没有 fix_by"


def test_parse_error_has_no_control_chars_or_full_sql() -> None:
    acl = RoleACL(role_code="r", allowed_tables={"t": ["*"]})
    sql = "SELECT a FROM t WHERE (" + "x = 1 AND " * 30 + "y = 2"
    with pytest.raises(SqlParseFailed) as exc:
        validate_sql(sql, acl)
    msg = exc.value.message
    assert "\x1b" not in msg and "\n" not in msg
    assert len(msg) < 260, msg
    assert exc.value.details and "line" in exc.value.details


def test_forbidden_root_type_reads_as_plain_language() -> None:
    acl = RoleACL(role_code="r", allowed_tables={"t": ["*"]})
    with pytest.raises(VangoghError) as exc:
        validate_sql("DELETE FROM t", acl)
    assert exc.value.code == "FORBIDDEN_STMT"
    assert "只允许 SELECT" in exc.value.message


def test_server_errors_do_not_name_client_commands() -> None:
    src = (REPO / "src/vangogh/common/errors.py").read_text(encoding="utf-8")
    assert "/vangogh:" not in src and "fix_command" not in src


def test_instructions_follow_current_config(monkeypatch):
    """上限数字每次按当前配置渲染，配置重载后不会留着旧数字。"""
    from types import SimpleNamespace

    from vangogh.gateway import instructions

    def fake(limit, nbytes, engine="duckdb"):
        bm = SimpleNamespace(mcp_default_limit=limit, mcp_max_result_bytes=nbytes, row_limit=9999)
        return lambda: SimpleNamespace(
            business_limits=bm, business_db=SimpleNamespace(engine=engine)
        )

    monkeypatch.setattr(instructions, "get_config", fake(123, 50 * 1024))
    first = instructions.server_instructions()
    monkeypatch.setattr(instructions, "get_config", fake(77, 20 * 1024, "mysql"))
    second = instructions.server_instructions()
    assert "123" in first and "50" in first
    assert "77" in second and "20" in second and "123" not in second
    # 本地方言说明随引擎变，不留占位符
    assert "按 DuckDB 方言写" in first and "按 MySQL 方言写" in second
    assert "{local_dialect_rule}" not in first + second
