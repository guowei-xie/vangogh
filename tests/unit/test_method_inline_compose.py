"""method.script_example：进入 content_hash；methods.md 不再内嵌 fence，改为指向
本地 invoker。脚本 + params_schema 通过角色包文件分发（manifest.methods[]）。

不开 DB：直接构造 MethodDef 与调用 role_pack_svc 的纯函数。
"""
from __future__ import annotations

from vangogh.admin.services import content_svc, role_pack_svc
from vangogh.common.models import MethodDef


def _make_method(
    *,
    code: str = "kpi_trend",
    name: str = "KPI 趋势",
    description: str = "画图说明",
    script_example: str | None = None,
    script_recommended_deps: str | None = None,
    params_schema: list[dict] | None = None,
) -> MethodDef:
    return MethodDef(
        code=code,
        name=name,
        description=description,
        enabled=True,
        content_hash="",
        script_example=script_example,
        script_recommended_deps=script_recommended_deps,
        params_schema=params_schema,
    )


def test_method_hash_unchanged_when_example_absent():
    me = _make_method()
    legacy = content_svc.compute_method_hash(name=me.name, description=me.description)
    assert content_svc.hash_for(me) == legacy


def test_method_hash_changes_with_example():
    bare = content_svc.hash_for(_make_method())
    with_eg = content_svc.hash_for(
        _make_method(script_example="print('hi')", script_recommended_deps="matplotlib")
    )
    assert bare != with_eg


def test_method_hash_changes_when_deps_change():
    a = content_svc.hash_for(_make_method(script_example="x", script_recommended_deps="a"))
    b = content_svc.hash_for(_make_method(script_example="x", script_recommended_deps="b"))
    assert a != b


def test_method_hash_changes_when_params_schema_change():
    a = content_svc.hash_for(_make_method(script_example="x", params_schema=[]))
    b = content_svc.hash_for(
        _make_method(
            script_example="x",
            params_schema=[{"name": "term", "type": "string", "required": True}],
        )
    )
    assert a != b


def test_example_block_empty_when_no_example():
    me = _make_method()
    assert role_pack_svc._format_method_example_block(me) == ""


def test_example_block_points_to_local_invoker_without_fence():
    me = _make_method(
        code="kpi_trend",
        script_example="import matplotlib\nprint('ok')",
        script_recommended_deps="matplotlib, pandas",
    )
    block = role_pack_svc._format_method_example_block(me)
    # 不再内嵌 fenced 代码块
    assert "```python" not in block
    assert "import matplotlib" not in block
    # 引导到本地 invoker
    assert "methods/run.py kpi_trend" in block
    assert "methods/kpi_trend.json" in block
    # 推荐依赖透出
    assert "推荐依赖：matplotlib, pandas" in block
    # 明确禁止 LLM 自己重写参数化
    assert "不要手写参数化" in block


def test_example_block_omits_deps_hint_when_blank():
    me = _make_method(code="x_method", script_example="print(1)")
    block = role_pack_svc._format_method_example_block(me)
    assert "methods/run.py x_method" in block
    assert "推荐依赖" not in block
