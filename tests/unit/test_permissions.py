"""权限注册表完整性测试。"""
from __future__ import annotations

import pytest

from vangogh.common.errors import VangoghError
from vangogh.common.permissions import (
    ALL_PERMISSIONS,
    PERMISSION_CODES,
    grouped_for_picker,
    validate_codes,
)


def test_codes_are_unique():
    codes = [p.code for p in ALL_PERMISSIONS]
    assert len(codes) == len(set(codes))


def test_codes_count_matches_design():
    # 权限码总数。增删权限模块时同步改这里与 PRD §6（沿革看 git log，别在此堆积）。
    assert len(PERMISSION_CODES) == 30


# duckdb.query 是历史遗留 code（已写入 admin_role_permissions 落库授权，改名即失效），
# 模块归属 business_db；除它之外 code 必须严格等于 module.action。
_LEGACY_CODE_EXCEPTIONS = {"duckdb.query"}


def test_each_code_is_module_dot_action():
    for p in ALL_PERMISSIONS:
        if p.code not in _LEGACY_CODE_EXCEPTIONS:
            assert p.code == f"{p.module}.{p.action}"
        assert p.action in {"read", "write"}


def test_grouped_for_picker_covers_every_code():
    groups = grouped_for_picker()
    all_codes = {item["code"] for g in groups for item in g["permissions"]}  # type: ignore[index]
    assert all_codes == PERMISSION_CODES


def test_validate_codes_accepts_known():
    validate_codes(["tokens.read", "audit.read"])


def test_validate_codes_rejects_unknown():
    with pytest.raises(VangoghError) as ei:
        validate_codes(["tokens.read", "made.up.code"])
    assert ei.value.code == "UNKNOWN_PERMISSION"
    assert "made.up.code" in (ei.value.details or {}).get("unknown", [])
