"""提案池支持 system_prompt / workflow 两类新资产（配置 + payload 校验）。"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from vangogh.admin.services import change_proposal_svc
from vangogh.common.errors import VangoghError
from vangogh.common.models import (
    ChangeProposal,
    ChangeProposalRevision,
    SqlTemplate,
    SystemAgent,
    SystemPromptDef,
    TablesMeta,
    WorkflowDef,
)


def test_asset_spec_contains_new_kinds():
    spec = change_proposal_svc._ASSET_SPEC
    assert "system_prompt" in spec
    assert spec["system_prompt"]["model"] is SystemPromptDef
    assert spec["system_prompt"]["required"] == ("name", "content")

    assert "workflow" in spec
    assert spec["workflow"]["model"] is WorkflowDef
    assert spec["workflow"]["required"] == ("name", "workflow_md")
    assert spec["workflow"]["optional"] == ("contract", "description")


def test_target_kinds_tuple_covers_new_assets():
    assert "system_prompt" in change_proposal_svc.TARGET_KINDS
    assert "workflow" in change_proposal_svc.TARGET_KINDS
    assert "role_pack_version" in change_proposal_svc.TARGET_KINDS
    assert "role_pack_meta" in change_proposal_svc.TARGET_KINDS
    assert "system_agent" in change_proposal_svc.TARGET_KINDS


def test_validate_payload_missing_content_rejected_for_system_prompt():
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload("system_prompt", {"name": "x"})
    assert ei.value.code == "CP_PAYLOAD_MISSING_FIELD"
    assert "content" in ei.value.details["missing"]


def test_validate_payload_missing_workflow_md_rejected_for_workflow():
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload("workflow", {"name": "x"})
    assert ei.value.code == "CP_PAYLOAD_MISSING_FIELD"
    assert "workflow_md" in ei.value.details["missing"]


def test_validate_payload_rejects_list_for_method_script_deps():
    # 复现并防回归：method.script_recommended_deps 是 String(255)，传数组会在 apply
    # 的 compute_method_hash str.join 处炸成裸 500；现在 add_revision/apply 入口直接 422。
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload(
            "method",
            {
                "name": "m",
                "description": "d",
                "script_recommended_deps": ["pandas>=2.0"],
            },
        )
    assert ei.value.code == "CP_PAYLOAD_INVALID_TYPE"
    fields = [b["field"] for b in ei.value.details["invalid"]]
    assert "script_recommended_deps" in fields


def test_validate_payload_accepts_string_method_script_deps():
    change_proposal_svc._validate_payload(
        "method",
        {
            "name": "m",
            "description": "d",
            "script_example": "print(1)",
            "script_recommended_deps": "pandas>=2.0, numpy>=1.24",
        },
    )


def test_validate_payload_rejects_string_for_metric_drilldown_dims():
    # 反向：JSON 数组字段传成字符串也应被拦下。
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload(
            "metric",
            {"name": "x", "definition": "d", "drilldown_dims": "term,sku"},
        )
    assert ei.value.code == "CP_PAYLOAD_INVALID_TYPE"


def test_validate_payload_skips_none_optional_fields():
    # None 视为未提供，可空字段不触发类型校验。
    change_proposal_svc._validate_payload(
        "method",
        {"name": "m", "description": "d", "script_recommended_deps": None},
    )


def test_validate_payload_accepts_minimal_system_prompt():
    change_proposal_svc._validate_payload(
        "system_prompt", {"name": "agent", "content": "hello"}
    )


def test_validate_payload_accepts_minimal_workflow():
    # contract 是 optional；最小载荷只要求 name+workflow_md
    change_proposal_svc._validate_payload(
        "workflow", {"name": "wf", "workflow_md": "# title"}
    )


def test_validate_payload_missing_version_rejected_for_role_pack_version():
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload(
            "role_pack_version", {"system_prompt_code": "ops__system_prompt"}
        )
    assert ei.value.code == "CP_PAYLOAD_MISSING_FIELD"
    assert "version" in ei.value.details["missing"]


def test_validate_payload_accepts_minimal_role_pack_version():
    change_proposal_svc._validate_payload(
        "role_pack_version",
        {"version": "2026.05.19.1", "system_prompt_code": "ops__system_prompt"},
    )


async def test_create_role_pack_version_proposal_requires_new_kind():
    session = AsyncMock()
    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc.create_proposal(
            session,
            target_kind="role_pack_version",
            target_code="ops",
            kind="update",
            created_by=None,
        )
    assert ei.value.code == "CP_BAD_KIND_VALUE"


def _scalar_result(value):
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    return r


async def test_apply_role_pack_version_proposal_creates_draft(monkeypatch):
    proposal = ChangeProposal(
        id=1,
        target_kind="role_pack_version",
        target_code="ops",
        kind="new",
        status="proposed",
        selected_revision_id=10,
    )
    revision = ChangeProposalRevision(
        id=10,
        proposal_id=1,
        source="agent",
        author="tester",
        payload={
            "version": "2026.05.19.1",
            "system_prompt_code": "ops__system_prompt",
        },
    )
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[_scalar_result(proposal), _scalar_result(revision)]
    )
    session.add = MagicMock()

    called = {}

    async def fake_compose_version(session_arg, role_code, req, *, commit=True):
        called["role_code"] = role_code
        called["version"] = req.version
        called["commit"] = commit
        return {
            "role_pack_id": 1,
            "version": req.version,
            "checksum": "sha256:test",
        }

    monkeypatch.setattr(
        change_proposal_svc.role_pack_svc, "compose_version", fake_compose_version
    )

    result = await change_proposal_svc.apply_proposal(
        session, proposal_id=1, revision_id=10, reviewer="reviewer"
    )

    assert result == {
        "role_pack_id": 1,
        "version": "2026.05.19.1",
        "checksum": "sha256:test",
        "content_hash": "test",
    }
    assert called == {"role_code": "ops", "version": "2026.05.19.1", "commit": False}
    assert proposal.status == "merged"
    assert proposal.reviewer == "reviewer"
    assert session.commit.await_count == 1


def test_validate_payload_missing_fields_rejected_for_system_agent():
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload("system_agent", {"name": "data-collector"})
    assert ei.value.code == "CP_PAYLOAD_MISSING_FIELD"
    missing = ei.value.details["missing"]
    assert "version" in missing
    assert "content_md" in missing


def test_validate_payload_accepts_minimal_system_agent():
    change_proposal_svc._validate_payload(
        "system_agent",
        {"name": "data-collector", "version": "0.4.0", "content_md": "# hi"},
    )


async def test_apply_system_agent_proposal_creates_draft(monkeypatch):
    proposal = ChangeProposal(
        id=2,
        target_kind="system_agent",
        target_code="data-collector",
        kind="update",
        status="proposed",
        selected_revision_id=20,
    )
    revision = ChangeProposalRevision(
        id=20,
        proposal_id=2,
        source="agent",
        author="tester",
        payload={
            "name": "data-collector",
            "version": "0.4.0",
            "content_md": "# data collector v0.4.0",
            "change_summary": "加入异议拆解",
        },
    )
    existing_active = SystemAgent(
        id=99, name="data-collector", version="0.3.0", content_md="x",
        checksum="sha256:x", status="active",
    )
    session = AsyncMock()
    # 调用顺序：_require_proposal → _require_revision → _write_system_agent
    # 里的两次查询（(name,version) 去重 + 同 name active 查找）
    session.execute = AsyncMock(side_effect=[
        _scalar_result(proposal),
        _scalar_result(revision),
        _scalar_result(None),            # (name, version) 未冲突
        _scalar_result(existing_active), # 同 name 已有 active → kind=update 合法
    ])
    added: list = []
    session.add = MagicMock(side_effect=lambda obj: added.append(obj))
    session.flush = AsyncMock()
    session.commit = AsyncMock()

    result = await change_proposal_svc.apply_proposal(
        session, proposal_id=2, revision_id=20, reviewer="reviewer",
    )

    assert result["system_agent_status"] == "draft"
    assert "release" in result["release_hint"]
    drafts = [o for o in added if isinstance(o, SystemAgent)]
    assert len(drafts) == 1
    assert drafts[0].status == "draft"
    assert drafts[0].version == "0.4.0"
    # 老 active 不应被改动（release 留给运营）
    assert existing_active.status == "active"
    assert proposal.status == "merged"


async def test_apply_system_agent_rejects_payload_name_mismatch():
    proposal = ChangeProposal(
        id=3, target_kind="system_agent", target_code="data-collector",
        kind="update", status="proposed", selected_revision_id=30,
    )
    revision = ChangeProposalRevision(
        id=30, proposal_id=3, source="agent", author="tester",
        payload={"name": "other-agent", "version": "1.0.0", "content_md": "x"},
    )
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _scalar_result(proposal),
        _scalar_result(revision),
    ])
    session.add = MagicMock()

    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc.apply_proposal(
            session, proposal_id=3, revision_id=30, reviewer="reviewer",
        )
    assert ei.value.code == "CP_BAD_PAYLOAD"
    assert proposal.status == "proposed"


async def test_apply_system_agent_rejects_duplicate_version():
    proposal = ChangeProposal(
        id=4, target_kind="system_agent", target_code="data-collector",
        kind="update", status="proposed", selected_revision_id=40,
    )
    revision = ChangeProposalRevision(
        id=40, proposal_id=4, source="agent", author="tester",
        payload={"name": "data-collector", "version": "0.3.0", "content_md": "x"},
    )
    existing_dup = SystemAgent(
        id=100, name="data-collector", version="0.3.0", content_md="x",
        checksum="sha256:x", status="active",
    )
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _scalar_result(proposal),
        _scalar_result(revision),
        _scalar_result(existing_dup),  # (name, version) 冲突
    ])
    session.add = MagicMock()

    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc.apply_proposal(
            session, proposal_id=4, revision_id=40, reviewer="reviewer",
        )
    assert ei.value.code == "SYSTEM_AGENT_EXISTS"
    assert proposal.status == "proposed"


async def test_apply_role_pack_version_proposal_preserves_version_exists(monkeypatch):
    proposal = ChangeProposal(
        id=1,
        target_kind="role_pack_version",
        target_code="ops",
        kind="new",
        status="proposed",
        selected_revision_id=10,
    )
    revision = ChangeProposalRevision(
        id=10,
        proposal_id=1,
        source="human",
        author="tester",
        payload={
            "version": "2026.05.19.1",
            "system_prompt_code": "ops__system_prompt",
        },
    )
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[_scalar_result(proposal), _scalar_result(revision)]
    )
    session.add = MagicMock()

    async def fake_compose_version(session_arg, role_code, req, *, commit=True):
        raise VangoghError("VERSION_EXISTS", "版本已存在", 409)

    monkeypatch.setattr(
        change_proposal_svc.role_pack_svc, "compose_version", fake_compose_version
    )

    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc.apply_proposal(
            session, proposal_id=1, revision_id=10, reviewer="reviewer"
        )

    assert ei.value.code == "VERSION_EXISTS"
    assert proposal.status == "proposed"
    session.commit.assert_not_awaited()


# ---------------- table_doc upsert ----------------

def test_asset_spec_table_doc_includes_schema_name():
    spec = change_proposal_svc._ASSET_SPEC["table_doc"]
    assert "schema_name" in spec["optional"]


async def test_write_table_doc_inserts_when_row_missing():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(None))
    added: list = []
    session.add = MagicMock(side_effect=lambda obj: added.append(obj))
    session.flush = AsyncMock()

    payload = {
        "table_name": "fact_order",
        "schema_name": "main",
        "description": "订单事实表",
        "columns_json": [{"name": "id", "type": "BIGINT"}],
        "sensitivity": "internal",
    }
    result = await change_proposal_svc._write_table_doc(session, payload)

    assert result == {"asset_id": "fact_order", "content_hash": None}
    assert len(added) == 1
    row = added[0]
    assert isinstance(row, TablesMeta)
    assert row.name == "fact_order"
    assert row.schema_name == "main"
    assert row.description == "订单事实表"
    assert row.columns_json == [{"name": "id", "type": "BIGINT"}]
    assert row.sensitivity == "internal"
    assert row.last_synced_at is not None


async def test_write_table_doc_insert_rejects_missing_schema():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(None))
    session.add = MagicMock()

    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc._write_table_doc(
            session,
            {"table_name": "fact_order", "description": "x"},
        )
    assert ei.value.code == "CP_PAYLOAD_INVALID"
    session.add.assert_not_called()


async def test_write_table_doc_updates_existing_row():
    existing = TablesMeta(
        name="fact_order",
        schema_name="main",
        description="旧描述",
        sensitivity="internal",
        columns_json=[{"name": "id"}],
    )
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(existing))
    session.add = MagicMock()
    session.flush = AsyncMock()

    payload = {
        "table_name": "fact_order",
        "description": "新描述",
        "sensitivity": "sensitive",
        "columns_json": [{"name": "id"}, {"name": "user_id"}],
    }
    await change_proposal_svc._write_table_doc(session, payload)

    session.add.assert_not_called()
    assert existing.description == "新描述"
    assert existing.sensitivity == "sensitive"
    assert existing.columns_json == [{"name": "id"}, {"name": "user_id"}]
    assert existing.last_synced_at is not None


def test_serialize_table_doc_includes_schema_name():
    row = TablesMeta(
        name="fact_order",
        schema_name="main",
        description="desc",
        sensitivity="internal",
        columns_json=[],
    )
    payload = change_proposal_svc._serialize_asset("table_doc", row)
    assert payload["schema_name"] == "main"
    assert payload["table_name"] == "fact_order"


# ---------------- role_pack_meta ----------------


def test_validate_role_pack_meta_accepts_description_only():
    change_proposal_svc._validate_payload(
        "role_pack_meta", {"description": "新版路由摘要"}
    )


def test_validate_role_pack_meta_accepts_name_only():
    change_proposal_svc._validate_payload(
        "role_pack_meta", {"name": "重命名后的角色"}
    )


def test_validate_role_pack_meta_rejects_empty_payload():
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload("role_pack_meta", {})
    assert ei.value.code == "CP_PAYLOAD_MISSING_FIELD"
    assert "name|description" in ei.value.details["missing"]


def test_validate_role_pack_meta_rejects_extra_fields():
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload(
            "role_pack_meta", {"description": "x", "version": "0.1"}
        )
    assert ei.value.code == "CP_BAD_PAYLOAD"


def test_validate_role_pack_meta_rejects_non_string_description():
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload(
            "role_pack_meta", {"description": 123}
        )
    assert ei.value.code == "CP_BAD_PAYLOAD"


def test_validate_role_pack_meta_rejects_bad_name():
    with pytest.raises(VangoghError) as ei:
        change_proposal_svc._validate_payload(
            "role_pack_meta", {"name": ""}
        )
    assert ei.value.code == "CP_BAD_PAYLOAD"


async def test_create_role_pack_meta_proposal_rejects_kind_new():
    session = AsyncMock()
    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc.create_proposal(
            session,
            target_kind="role_pack_meta",
            target_code="ecom-ops-analyst",
            kind="new",
            created_by=None,
        )
    assert ei.value.code == "CP_BAD_KIND_VALUE"


async def test_create_role_pack_meta_proposal_404_when_role_missing():
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_scalar_result(None)])
    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc.create_proposal(
            session,
            target_kind="role_pack_meta",
            target_code="ghost-role",
            kind="update",
            created_by=None,
        )
    assert ei.value.code == "ROLE_PACK_NOT_FOUND"


def test_serialize_role_pack_meta_returns_name_and_description():
    role = MagicMock()
    role.name = "电商经营分析师"
    role.description = "现状摘要"
    payload = change_proposal_svc._serialize_asset("role_pack_meta", role)
    assert payload == {"name": "电商经营分析师", "description": "现状摘要"}


async def test_apply_role_pack_meta_proposal_calls_patch_meta(monkeypatch):
    proposal = ChangeProposal(
        id=1,
        target_kind="role_pack_meta",
        target_code="ecom-ops-analyst",
        kind="update",
        status="proposed",
        selected_revision_id=10,
    )
    revision = ChangeProposalRevision(
        id=10,
        proposal_id=1,
        source="agent",
        author="tester",
        payload={"description": "新版路由摘要"},
    )
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[_scalar_result(proposal), _scalar_result(revision)]
    )
    session.add = MagicMock()

    captured: dict = {}

    async def fake_patch(session_arg, role_code, *, name, description, commit=True):
        captured["role_code"] = role_code
        captured["name"] = name
        captured["description"] = description
        captured["commit"] = commit
        return {
            "ok": True,
            "code": role_code,
            "name": "电商经营分析师",
            "description": description or "",
        }

    monkeypatch.setattr(
        change_proposal_svc.role_pack_svc, "patch_role_pack_meta", fake_patch
    )

    result = await change_proposal_svc.apply_proposal(
        session, proposal_id=1, revision_id=10, reviewer="reviewer"
    )

    assert captured == {
        "role_code": "ecom-ops-analyst",
        "name": None,
        "description": "新版路由摘要",
        "commit": False,
    }
    assert result["code"] == "ecom-ops-analyst"
    assert result["description"] == "新版路由摘要"
    # role_pack_meta 不合成 content_hash；AuditLog.payload_hash 会留空（与 table_doc 同款）
    assert "content_hash" not in result
