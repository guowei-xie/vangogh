"""Chunk 13/14：全局 Agent + ComposeVersion 兜底。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from vangogh.admin.schemas import (
    ComposeVersionReq,
    SystemAgentCreateReq,
    SystemAgentPatchReq,
)


def test_compose_version_rejects_agents_field():
    """Chunk 13：agents 字段已从 schema 删除，POST 携带必须 422。"""
    with pytest.raises(ValidationError):
        ComposeVersionReq(
            version="2026.05.15.1",
            system_prompt_code="ops__system_prompt",
            agents=[{"name": "data-collector"}],  # type: ignore[call-arg]
        )


def test_compose_version_rejects_tables_md():
    """Chunk 14：三件套 markdown 是只读派生物，不接受入参。"""
    with pytest.raises(ValidationError):
        ComposeVersionReq(
            version="2026.05.15.1",
            system_prompt_code="ops__system_prompt",
            tables_md="anything",  # type: ignore[call-arg]
        )


def test_compose_version_rejects_metrics_md():
    with pytest.raises(ValidationError):
        ComposeVersionReq(
            version="2026.05.15.1",
            system_prompt_code="ops__system_prompt",
            metrics_md="anything",  # type: ignore[call-arg]
        )


def test_compose_version_rejects_inline_system_prompt():
    """Chunk 18：system_prompt 升级为资产，请求体不再接受 raw 字符串字段。"""
    with pytest.raises(ValidationError):
        ComposeVersionReq(
            version="2026.05.15.1",
            system_prompt="raw inline text",  # type: ignore[call-arg]
        )


def test_compose_version_rejects_inline_workflows():
    """Chunk 18：workflow 升级为资产，请求体只接受 workflow_codes。"""
    with pytest.raises(ValidationError):
        ComposeVersionReq(
            version="2026.05.15.1",
            system_prompt_code="ops__system_prompt",
            workflows=[{"code": "x", "name": "y", "workflow_md": "z"}],  # type: ignore[call-arg]
        )


def test_compose_version_accepts_minimal():
    req = ComposeVersionReq(
        version="2026.05.15.1", system_prompt_code="ops__system_prompt"
    )
    assert req.metric_codes == []
    assert req.table_acl == []
    assert req.workflow_codes == []


def test_system_agent_schemas_basic():
    create = SystemAgentCreateReq(name="data-collector", version="v1", content_md="# body")
    assert create.change_summary is None
    patch = SystemAgentPatchReq(content_md="updated")
    dumped = patch.model_dump(exclude_unset=True)
    assert dumped == {"content_md": "updated"}


def test_role_pack_manifest_no_agents_key():
    """compose_version 不再写入 manifest.agents（Chunk 13）。"""
    import inspect

    from vangogh.admin.services import role_pack_svc

    src = inspect.getsource(role_pack_svc.compose_version)
    assert '"agents"' not in src, "manifest 不应再包含 agents 键"
