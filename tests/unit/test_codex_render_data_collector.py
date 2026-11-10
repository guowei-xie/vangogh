from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (
    REPO_ROOT
    / "plugins"
    / "codex"
    / "vangogh"
    / "scripts"
    / "render_data_collector.py"
)


def load_module():
    spec = importlib.util.spec_from_file_location("render_data_collector", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_overlay_documents_lightweight_submit_feedback_contract(tmp_path: Path) -> None:
    mod = load_module()
    source = tmp_path / "source.md"
    destination = tmp_path / "data-collector.md"
    source.write_text("# agent\n", encoding="utf-8")

    mod.render(source, destination)

    content = destination.read_text(encoding="utf-8")
    assert "role_code" in content
    assert "batch_id" in content
    assert "source_session_hash" in content
    assert "session_scenario" in content
    assert "expected_outcome" in content
    assert "可验证" in content
    assert "最小字段为" in content
    assert "target_kind" in content
    assert "target_code" in content
    assert "asset_payload" in content
    assert "素材/提案阶段再结构化" in content
    assert "gateway_tool.py submit_feedback" in content
    assert "不要手写 `urllib`" in content
    assert "失败时保留 staging 文件" in content
