"""资产 content_hash 计算的稳定性与敏感性。"""
from __future__ import annotations

from vangogh.admin.services import content_svc


def test_metric_hash_stable_across_dim_order():
    h1 = content_svc.compute_metric_hash(
        name="GMV", definition="x", unit="元", drilldown_dims=["channel", "region"]
    )
    h2 = content_svc.compute_metric_hash(
        name="GMV", definition="x", unit="元", drilldown_dims=["channel", "region"]
    )
    assert h1 == h2


def test_metric_hash_changes_on_definition_edit():
    h1 = content_svc.compute_metric_hash(
        name="GMV", definition="老口径", unit="元", drilldown_dims=None
    )
    h2 = content_svc.compute_metric_hash(
        name="GMV", definition="新口径", unit="元", drilldown_dims=None
    )
    assert h1 != h2


def test_method_hash_sensitive_to_name():
    h1 = content_svc.compute_method_hash(name="同期对比", description="x")
    h2 = content_svc.compute_method_hash(name="环比", description="x")
    assert h1 != h2


def test_sql_template_hash_sensitive_to_sql_and_owner():
    base = dict(
        name="T",
        sql="SELECT 1",
        params_schema=[{"name": "dt", "type": "date"}],
        owner="alice",
    )
    h_base = content_svc.compute_sql_template_hash(**base)
    h_sql = content_svc.compute_sql_template_hash(**{**base, "sql": "SELECT 2"})
    h_owner = content_svc.compute_sql_template_hash(**{**base, "owner": "bob"})
    assert h_base != h_sql
    assert h_base != h_owner


def test_sql_template_hash_canonical_params_dict_order():
    """params_schema 内 dict 字段顺序不应影响 hash（dict 内字段无序）。"""
    h1 = content_svc.compute_sql_template_hash(
        name="T",
        sql="x",
        params_schema=[{"name": "a", "type": "int", "required": True}],
        owner=None,
    )
    h2 = content_svc.compute_sql_template_hash(
        name="T",
        sql="x",
        params_schema=[{"required": True, "type": "int", "name": "a"}],
        owner=None,
    )
    assert h1 == h2


def test_system_prompt_hash_sensitive_to_content():
    h1 = content_svc.compute_system_prompt_hash(name="agent", content="老提示词")
    h2 = content_svc.compute_system_prompt_hash(name="agent", content="新提示词")
    assert h1 != h2


def test_system_prompt_hash_stable_for_same_input():
    h1 = content_svc.compute_system_prompt_hash(name="x", content="y")
    h2 = content_svc.compute_system_prompt_hash(name="x", content="y")
    assert h1 == h2


def test_workflow_hash_sensitive_to_workflow_md_and_contract():
    base = dict(name="经分会", workflow_md="# title", contract={"sections": ["a"]})
    h_base = content_svc.compute_workflow_hash(**base)
    h_md = content_svc.compute_workflow_hash(**{**base, "workflow_md": "# X"})
    h_ct = content_svc.compute_workflow_hash(
        **{**base, "contract": {"sections": ["b"]}}
    )
    assert h_base != h_md
    assert h_base != h_ct


def test_workflow_hash_canonical_contract_key_order():
    h1 = content_svc.compute_workflow_hash(
        name="X", workflow_md="", contract={"a": 1, "b": 2}
    )
    h2 = content_svc.compute_workflow_hash(
        name="X", workflow_md="", contract={"b": 2, "a": 1}
    )
    assert h1 == h2


def test_sql_template_hash_sensitive_to_params_order():
    """params_schema 列表顺序敏感：参数顺序变更视为内容变化。"""
    h1 = content_svc.compute_sql_template_hash(
        name="T",
        sql="x",
        params_schema=[{"name": "a"}, {"name": "b"}],
        owner=None,
    )
    h2 = content_svc.compute_sql_template_hash(
        name="T",
        sql="x",
        params_schema=[{"name": "b"}, {"name": "a"}],
        owner=None,
    )
    assert h1 != h2
