"""`vangogh_admin.py inventory overview` 的角色包全景汇总。

这份测试的核心是一条**回归锚**：`with_released_version` 必须真的数出 5。

历史上这里是 `sum(1 for r in rps if r.get("status") == "released")`，恒为 0——
因为 "released" 只是 RolePackVersion.status 的取值，RolePack.status 的 DB 枚举是
draft/active/archived，MySQL 层面就存不进 "released"。一个看起来像数据的常量假值，
在生产上骗了三个月（后台前端口径一直是对的，只有走 CLI 的 agent 被骗）。

根因是本 skill 自己的 references/data-model.md 把枚举写错了、代码照抄，所以除了这份
测试，那份文档也必须同步——否则下一个人还会照着写错。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_SCRIPTS = (
    Path(__file__).resolve().parents[2] / "skills" / "vangogh-operate" / "scripts"
)


def _load_vangogh_admin() -> Any:
    """按路径加载 vangogh_admin.py（它随 skill 发布，不在 vangogh 包内）。

    模块顶层无副作用：只做 sys.path.insert + from audit import ...，
    _load_config 只在 main() 里调，所以 import 不会去读凭据文件。
    """
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "vangogh_admin_under_test", _SCRIPTS / "vangogh_admin.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_ADMIN = _load_vangogh_admin()

# 2026-08-28 生产实测形态：6 个未归档角色包，5 个有 released 的 current_version
_PROD_SNAPSHOT: list[dict[str, Any]] = [
    {"code": "ecom-ops-analyst", "status": "active", "current_version": "2026.08.28.1",
     "current_version_stale_ref_count": 0},
    {"code": "annual-ops-analyst", "status": "active", "current_version": "2026.08.28.1",
     "current_version_stale_ref_count": 0},
    {"code": "ecom-sales-analyst", "status": "draft", "current_version": None,
     "current_version_stale_ref_count": 0},
    {"code": "ecom-eda-bot", "status": "active", "current_version": "2026.08.04.1",
     "current_version_stale_ref_count": 0},
    {"code": "financial-analyst", "status": "active", "current_version": "2026.08.24.1",
     "current_version_stale_ref_count": 0},
    {"code": "ecom-abtest-analyst", "status": "active", "current_version": "2026.08.19.1",
     "current_version_stale_ref_count": 0},
]


def test_production_snapshot_counts_released_packs() -> None:
    """回归锚：这个数字曾经恒为 0。"""
    out = _ADMIN._summarize_role_packs(_PROD_SNAPSHOT)
    assert out["total_unarchived"] == 6
    assert out["with_released_version"] == 5
    assert out["draft_only"] == 1
    assert out["draft_only_codes"] == ["ecom-sales-analyst"]
    assert "status_current_version_mismatch" not in out


def test_released_keyword_is_not_used_as_pack_status() -> None:
    """防呆：即便有人手工往库里塞了 status='released'，也不能被算成已发布。

    口径必须挂在 current_version 上——"released" 这个词在角色包层面没有意义。
    """
    rows = [{"code": "weird", "status": "released", "current_version": None}]
    out = _ADMIN._summarize_role_packs(rows)
    assert out["with_released_version"] == 0
    assert out["draft_only_codes"] == ["weird"]


def test_status_and_current_version_mismatch_is_surfaced() -> None:
    """两个字段由 release/unrelease/archive 三处事务同时写，不同值即库被手工改过。"""
    rows = [
        {"code": "a", "status": "active", "current_version": None},
        {"code": "b", "status": "draft", "current_version": "1.0.0"},
        {"code": "c", "status": "active", "current_version": "1.0.0"},
    ]
    out = _ADMIN._summarize_role_packs(rows)
    assert out["status_current_version_mismatch"] == ["a", "b"]


def test_stale_ref_count_is_aggregated() -> None:
    """列表接口白送的字段，零额外请求，直接回答"哪些发布版落后于资产"。"""
    rows = [
        {"code": "a", "status": "active", "current_version": "1", "current_version_stale_ref_count": 3},
        {"code": "b", "status": "active", "current_version": "1", "current_version_stale_ref_count": 0},
        {"code": "c", "status": "active", "current_version": "1"},
    ]
    out = _ADMIN._summarize_role_packs(rows)
    assert out["current_version_stale_ref_gt0"] == 1


def test_empty_input() -> None:
    out = _ADMIN._summarize_role_packs([])
    assert out["total_unarchived"] == 0
    assert out["with_released_version"] == 0
    assert out["draft_only_codes"] == []
