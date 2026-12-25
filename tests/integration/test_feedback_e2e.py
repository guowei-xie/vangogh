"""模拟客户端通过 MCP gateway 向反馈池提交反馈（端到端测试）。

使用 FastAPI TestClient + mock AsyncSession，无需真实数据库。

覆盖场景：
  - 单条 / 多条 candidate 正常入池
  - batch_id 幂等：重复提交返回 deduped
  - 空 candidates → 422 FEEDBACK_EMPTY
  - preference 类 candidate → 422 FEEDBACK_PREFERENCE_LEAKED
  - 缺少 Authorization → 401 TOKEN_INVALID
  - token 不存在于 DB → 401 TOKEN_INVALID
"""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from vangogh.common.auth import generate_token, hash_token
from vangogh.common.db import get_session
from vangogh.common.models import Feedback
from vangogh.common.timebase import now_db
from vangogh.gateway.server import app

# ---------------------------------------------------------------------------
# 跳过内存限流（所有测试共享同一 token hash，5 req/s 会被积压触发）
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def bypass_rate_limit():
    with patch("vangogh.gateway.tool_audit.check_rate"):
        yield


# ---------------------------------------------------------------------------
# 固定测试身份
# ---------------------------------------------------------------------------
_RAW_TOKEN = generate_token()
_ROLE_CODE = "ops_analyst"
_ROLE_PACK_ID = 1
_TOKEN_ID = 1

_AUTH = {"Authorization": f"Bearer {_RAW_TOKEN}"}


# ---------------------------------------------------------------------------
# mock 构建工具
# ---------------------------------------------------------------------------

def _scalar_result(value) -> MagicMock:
    """封装 .scalar_one_or_none() / .scalars().first() 两种调用。"""
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    r.scalars.return_value.first.return_value = value
    return r


def _scalars_all_result(values: list) -> MagicMock:
    r = MagicMock()
    r.scalars.return_value.all.return_value = values
    return r


def _token_obj() -> MagicMock:
    t = MagicMock()
    t.id = _TOKEN_ID
    t.token_hash = hash_token(_RAW_TOKEN)
    t.user_label = "test_user"
    t.status = "active"
    t.expires_at = None
    # 刚用过：让 authenticate 的 last_used_at 节流判定短路，不触发额外的 UPDATE
    t.last_used_at = now_db()
    return t


def _role_pack_obj() -> MagicMock:
    rp = MagicMock()
    rp.id = _ROLE_PACK_ID
    rp.code = _ROLE_CODE
    rp.name = "运营分析师"
    rp.status = "active"
    return rp


def _existing_feedback(batch_id: str, candidates: list | None = None) -> MagicMock:
    f = MagicMock()
    f.id = 99
    f.batch_id = batch_id
    f.candidates_json = candidates if candidates is not None else []
    return f


def _make_session(existing_feedback: Feedback | None = None) -> AsyncMock:
    """按 submit_feedback 调用顺序安排 execute() side_effect。

    顺序：
      1. authenticate → select(Token)
      2. authenticate → select(TokenRolePack.role_pack_id)
      3. resolve_role  → select(RolePack)
      4. submit_feedback → select(Feedback) 幂等检查
    """
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar_result(_token_obj()),
            _scalars_all_result([_ROLE_PACK_ID]),
            _scalar_result(_role_pack_obj()),
            _scalar_result(existing_feedback),
        ]
    )

    async def _refresh(obj: object) -> None:
        obj.id = 42  # type: ignore[attr-defined]

    session.refresh = AsyncMock(side_effect=_refresh)
    session.add = MagicMock()
    session.commit = AsyncMock()
    return session


def _make_session_no_token() -> AsyncMock:
    """Token 查不到 → authenticate 返回 None → 401。"""
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(None))
    return session


# ---------------------------------------------------------------------------
# 依赖注入工具
# ---------------------------------------------------------------------------

def _inject(mock_session: AsyncMock) -> None:
    async def _dep():
        yield mock_session

    app.dependency_overrides[get_session] = _dep


def _eject() -> None:
    app.dependency_overrides.pop(get_session, None)


# ---------------------------------------------------------------------------
# 测试数据
# ---------------------------------------------------------------------------

def _candidates(n: int = 1) -> list[dict]:
    pool = [
        {
            "id": "C1",
            "category": "sql_template",
            "target_kind": "sql_template",
            "target_code": "channel_revenue_count",
            "summary": "新增渠道复购率模板",
            "diff_or_new": "+ SELECT channel, COUNT(*) FROM dwd_biz_revenue GROUP BY 1",
            "asset_payload": {
                "code": "channel_revenue_count",
                "name": "渠道收入笔数",
                "sql": "SELECT channel, COUNT(*) FROM dwd_biz_revenue GROUP BY 1",
                "params_schema": [],
                "owner": "data",
            },
        },
        {
            "id": "C2",
            "category": "metric",
            "target_kind": "metric",
            "target_code": "repurchase_rate",
            "summary": "复购率指标定义修订",
            "diff_or_new": "- 复购率 = 复购人数/总人数\n+ 复购率 = 复购人数/应复购人数",
        },
    ]
    return pool[:n]


def _batch_id() -> str:
    return str(uuid.uuid4())


_CTX = {
    "session_scenario": "用户在做复购分析，发现按渠道维度的指标在角色包里缺失。",
    "expected_outcome": "沉淀按渠道复购率 metric；验证：同问题不再多轮试错。",
}


def _payload(**fields) -> dict:
    body = dict(_CTX)
    body.update(fields)
    return body


# ---------------------------------------------------------------------------
# 正常入池
# ---------------------------------------------------------------------------

class TestHappyPath:
    def test_single_candidate_accepted(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(role_code=_ROLE_CODE, batch_id=_batch_id(),
                                  candidates=_candidates(1)),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 200
        body = r.json()
        assert body["accepted"] == 1
        assert body["deduped"] == 0
        assert body["feedback_id"] == 42

    def test_multi_candidate_accepted(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(role_code=_ROLE_CODE, batch_id=_batch_id(),
                                  candidates=_candidates(2)),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 200
        body = r.json()
        assert body["accepted"] == 2
        assert body["deduped"] == 0

    def test_source_session_hash_optional(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(
                        role_code=_ROLE_CODE,
                        batch_id=_batch_id(),
                        source_session_hash="sha256:abc123",
                        candidates=_candidates(1),
                    ),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 200
        assert r.json()["accepted"] == 1

    def test_lightweight_collect_staging_shape_accepted(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(
                        role_code=_ROLE_CODE,
                        batch_id=_batch_id(),
                        source_session_hash="fd5d32feb2d35625",
                        candidates=[
                            {
                                "id": "C1",
                                "category": "method",
                                "target_file": "references/methods.md",
                                "summary": "补充复购趋势/达标分析的有效统计周期判断规则",
                                "change_type": "add",
                                "diff_or_new": "最新统计周期不能简单取 MAX(month)，需要结合复购窗口判断。",
                                "risk": "需要确认异常日期的兜底规则。",
                                "user_confirmed": True,
                            },
                            {
                                "id": "C2",
                                "category": "sql_template",
                                "target_file": "references/sql_templates.md",
                                "summary": "修正 L1 运营侧追标 SQL 模板的 GROUP BY 字段",
                                "change_type": "modify",
                                "diff_or_new": "SELECT l.order_month AS month 时应 GROUP BY l.order_month。",
                                "risk": "需由内容运营确认实际模板是否仍存在该问题。",
                                "user_confirmed": True,
                            },
                            {
                                "id": "C3",
                                "category": "method",
                                "target_file": "references/methods.md",
                                "summary": "新增未达标班型按渠道拆解拖累贡献的方法",
                                "change_type": "add",
                                "diff_or_new": "按 goal_channel_type 下钻并计算拖累人数和贡献 pp。",
                                "risk": "细渠道粒度可能受映射冲突影响。",
                                "user_confirmed": True,
                            },
                        ],
                    ),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 200
        assert r.json()["accepted"] == 3


    def test_infra_bug_candidate_accepted(self):
        """infra_bug 类别（基建/网关故障反馈）应被接受，候选体可携带 trace_id 等顶层字段。"""
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(
                        role_code=_ROLE_CODE,
                        batch_id=_batch_id(),
                        candidates=[
                            {
                                "id": "C1",
                                "category": "infra_bug",
                                "target_kind": "infra_bug",
                                "summary": "电商经营宽表 run_query 持续 500（INTERNAL_ERROR）",
                                "change_type": "add",
                                "diff_or_new": (
                                    "1. 角色 ecom_ops_analyst\n"
                                    "2. SELECT 1 AS x FROM dwd_order_wide LIMIT 1\n"
                                    "3. 网关返回 HTTP 500 / code=INTERNAL_ERROR\n"
                                    "4. describe_table 同表元数据可读"
                                ),
                                "trace_id": "abc123def456",
                                "http_code": 500,
                                "error_signature": "INTERNAL_ERROR@db.query/mysql.strategy_superset.primary",
                                "failing_tool": "run_query",
                                "failing_table": "dwd_order_wide",
                                "user_confirmed": True,
                            },
                        ],
                    ),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 200
        body = r.json()
        assert body["accepted"] == 1


# ---------------------------------------------------------------------------
# 幂等性
# ---------------------------------------------------------------------------

class TestIdempotency:
    def test_duplicate_batch_id_deduped(self):
        bid = "batch-dup-001"
        session = _make_session(existing_feedback=_existing_feedback(bid, _candidates(1)))
        _inject(session)
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(role_code=_ROLE_CODE, batch_id=bid,
                                  candidates=_candidates(1)),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 200
        body = r.json()
        assert body["accepted"] == 0
        assert body["deduped"] == 1
        assert body["feedback_id"] == 99  # 原始行的 id
        # 判重限定在本 token：别人的同号批次不算重复
        dedupe_stmt = session.execute.call_args_list[3].args[0]
        sql = str(dedupe_stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "token_hash" in sql and hash_token(_RAW_TOKEN) in sql

    def test_same_batch_id_different_content_is_conflict(self):
        bid = "batch-dup-002"
        _inject(_make_session(existing_feedback=_existing_feedback(bid, _candidates(2))))
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(role_code=_ROLE_CODE, batch_id=bid,
                                  candidates=_candidates(1)),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 409
        err = r.json()["error"]
        assert err["code"] == "FEEDBACK_BATCH_CONFLICT" and err["fix_by"] == "model"
        assert "换一个批次号" in err["message"]

    def test_overlong_batch_id_is_readable_bad_request(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(role_code=_ROLE_CODE, batch_id="x" * 65,
                                  candidates=_candidates(1)),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 400
        err = r.json()["error"]
        assert err["code"] == "BAD_REQUEST" and "batch_id" in err["message"]


# ---------------------------------------------------------------------------
# 业务校验
# ---------------------------------------------------------------------------

class TestValidation:
    def test_empty_candidates_rejected(self):
        # 校验在 resolve_role 之后，session mock 需要前 3 次查询
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(role_code=_ROLE_CODE, batch_id=_batch_id(),
                                  candidates=[]),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 422
        assert r.json()["error"]["code"] == "FEEDBACK_EMPTY"

    def test_preference_candidate_rejected(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(
                        role_code=_ROLE_CODE,
                        batch_id=_batch_id(),
                        candidates=[{
                            "id": "C1", "category": "preference",
                            "summary": "喜欢深色主题", "diff_or_new": "dark",
                        }],
                    ),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 422
        assert r.json()["error"]["code"] == "FEEDBACK_PREFERENCE_LEAKED"

    def test_unknown_category_rejected(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(
                        role_code=_ROLE_CODE,
                        batch_id=_batch_id(),
                        candidates=[{
                            "id": "C1", "category": "bogus",
                            "summary": "s", "diff_or_new": "d",
                        }],
                    ),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 422
        assert r.json()["error"]["code"] == "FEEDBACK_BAD_CATEGORY"

    def test_too_many_candidates_rejected(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                cs = [
                    {"id": f"C{i}", "category": "sql_template",
                     "target_kind": "sql_template", "target_code": f"sql_{i}",
                     "summary": f"s{i}", "diff_or_new": "d",
                     "asset_payload": {
                         "code": f"sql_{i}",
                         "name": f"SQL {i}",
                         "sql": "SELECT 1",
                         "params_schema": [],
                         "owner": "data",
                     }}
                    for i in range(6)
                ]
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(role_code=_ROLE_CODE, batch_id=_batch_id(),
                                  candidates=cs),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 422
        assert r.json()["error"]["code"] == "FEEDBACK_TOO_MANY"

    def test_missing_required_field_rejected(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json=_payload(
                        role_code=_ROLE_CODE,
                        batch_id=_batch_id(),
                        candidates=[{"id": "C1", "category": "metric",
                                     "diff_or_new": "d"}],  # summary 缺失
                    ),
                    headers=_AUTH,
                )
        finally:
            _eject()

        assert r.status_code == 422
        assert r.json()["error"]["code"] == "FEEDBACK_MISSING_FIELD"
        assert "summary" in r.json()["error"]["details"]["missing"]

    def test_missing_session_scenario_rejected(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                body = _payload(role_code=_ROLE_CODE, batch_id=_batch_id(),
                                candidates=_candidates(1))
                body["session_scenario"] = "  "
                r = c.post("/mcp/v1/submit_feedback", json=body, headers=_AUTH)
        finally:
            _eject()
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "FEEDBACK_MISSING_SCENARIO"

    def test_missing_expected_outcome_rejected(self):
        _inject(_make_session())
        try:
            with TestClient(app) as c:
                body = _payload(role_code=_ROLE_CODE, batch_id=_batch_id(),
                                candidates=_candidates(1))
                body.pop("expected_outcome")
                r = c.post("/mcp/v1/submit_feedback", json=body, headers=_AUTH)
        finally:
            _eject()
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "FEEDBACK_MISSING_OUTCOME"


# ---------------------------------------------------------------------------
# 鉴权
# ---------------------------------------------------------------------------

class TestAuth:
    def test_missing_authorization_header(self):
        # extract_bearer 在 DB 查询前即抛出，无需 mock session
        with TestClient(app) as c:
            r = c.post(
                "/mcp/v1/submit_feedback",
                json=_payload(role_code=_ROLE_CODE, batch_id=_batch_id(),
                              candidates=_candidates(1)),
            )
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "TOKEN_INVALID"

    def test_non_bearer_scheme_rejected(self):
        with TestClient(app) as c:
            r = c.post(
                "/mcp/v1/submit_feedback",
                json=_payload(role_code=_ROLE_CODE, batch_id=_batch_id(),
                              candidates=_candidates(1)),
                headers={"Authorization": "Basic dXNlcjpwYXNz"},
            )
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "TOKEN_INVALID"

    def test_token_not_in_db_rejected(self):
        _inject(_make_session_no_token())
        try:
            with TestClient(app) as c:
                r = c.post(
                    "/mcp/v1/submit_feedback",
                    json={"role_code": _ROLE_CODE, "batch_id": _batch_id(),
                          "candidates": _candidates(1)},
                    headers={"Authorization": "Bearer valid_format_but_unknown"},
                )
        finally:
            _eject()

        assert r.status_code == 401
        assert r.json()["error"]["code"] == "TOKEN_INVALID"
