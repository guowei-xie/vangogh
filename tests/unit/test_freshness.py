"""impact_svc 过时检测的纯函数逻辑（不依赖 DB）。"""
from __future__ import annotations

from types import SimpleNamespace

from vangogh.admin.services import impact_svc


def test_stale_reason_fresh():
    asset = SimpleNamespace(enabled=True, content_hash="abc")
    assert impact_svc._stale_reason(asset, "abc") is None


def test_stale_reason_content_changed():
    asset = SimpleNamespace(enabled=True, content_hash="new")
    assert impact_svc._stale_reason(asset, "old") == "content_changed"


def test_stale_reason_disabled():
    asset = SimpleNamespace(enabled=False, content_hash="abc")
    assert impact_svc._stale_reason(asset, "abc") == "disabled"


def test_stale_reason_deleted():
    assert impact_svc._stale_reason(None, "abc") == "deleted"


def test_stale_reason_missing_snapshot():
    """旧 manifest 没有 asset_hashes 字段时，应视为过时（兜底）。"""
    asset = SimpleNamespace(enabled=True, content_hash="abc")
    assert impact_svc._stale_reason(asset, None) == "missing_snapshot"


def test_manifest_asset_codes_metric():
    m = {"metric_codes": ["a", "b"]}
    assert impact_svc.manifest_asset_codes(m, "metric") == ["a", "b"]


def test_manifest_asset_codes_method():
    m = {"method_codes": ["m1"]}
    assert impact_svc.manifest_asset_codes(m, "method") == ["m1"]


def test_manifest_asset_codes_sql_template():
    m = {"sql_templates": [{"id": "t1"}, {"id": "t2"}, {"name": "no_id"}]}
    assert impact_svc.manifest_asset_codes(m, "sql_template") == ["t1", "t2"]


def test_manifest_asset_codes_system_prompt():
    m = {"system_prompt_code": "ops__sp"}
    assert impact_svc.manifest_asset_codes(m, "system_prompt") == ["ops__sp"]


def test_manifest_asset_codes_system_prompt_missing():
    """老 manifest 没有 system_prompt_code 字段时应返回空列表（不报错）。"""
    assert impact_svc.manifest_asset_codes({}, "system_prompt") == []


def test_manifest_asset_codes_workflow():
    m = {"workflow_codes": ["r1", "r2"]}
    assert impact_svc.manifest_asset_codes(m, "workflow") == ["r1", "r2"]


def test_manifest_asset_codes_table_doc():
    """表元数据的引用来自 manifest.table_acl（不进 stale 检测，只服务引用反查）。"""
    m = {"table_acl": [{"table_name": "ads_a"}, {"table_name": "ads_b"}, {}]}
    assert impact_svc.manifest_asset_codes(m, "table_doc") == ["ads_a", "ads_b"]


def test_manifest_asset_codes_table_doc_missing():
    assert impact_svc.manifest_asset_codes({}, "table_doc") == []


def test_manifest_hash_lookup():
    m = {"asset_hashes": {"metric": {"gmv": "h1"}, "method": {}}}
    assert impact_svc._manifest_hash(m, "metric", "gmv") == "h1"
    assert impact_svc._manifest_hash(m, "metric", "missing") is None
    assert impact_svc._manifest_hash({}, "metric", "gmv") is None


def test_is_version_active_released():
    v = SimpleNamespace(status="released", version="v2")
    assert impact_svc.is_version_active(v, 1, set()) is True


def test_is_version_active_pinned_draft():
    v = SimpleNamespace(status="draft", version="v1")
    assert impact_svc.is_version_active(v, 1, {(1, "v1")}) is True


def test_is_version_active_inactive_draft():
    """被新版本替代后的旧 draft，且无人 Pin → 不再生效，不应纳入告警。"""
    v = SimpleNamespace(status="draft", version="v1")
    assert impact_svc.is_version_active(v, 1, {(1, "v2")}) is False
    assert impact_svc.is_version_active(v, 1, set()) is False
