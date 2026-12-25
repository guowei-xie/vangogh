"""LIMIT 透明度元数据：调用方据此判断结果是否被截断。

仅靠 row_count 看不出 "凑够 1000 行就停" vs "数据正好 1000 行"。
auto_limit_applied / auto_limit_truncated / effective_limit 三个字段
让模型在结果可能不完整时主动收紧过滤再查，避免基于截断样本下结论。
"""
from __future__ import annotations

from functools import partial

from vangogh.common import sql_guard as _sg

# 本文件覆盖 DuckDB 方言路径（远程 DuckDB 源）；本地业务库的 MySQL 方言见
# test_sql_guard_mysql.py。
validate_sql = partial(_sg.validate_sql, dialect="duckdb")



def test_no_limit_injects_default(ops_acl):
    r = validate_sql("SELECT dt FROM dwd_biz_revenue", ops_acl, default_limit=1000)
    assert r.auto_limit_applied is True
    assert r.auto_limit_truncated is False
    assert r.effective_limit == 1000


def test_explicit_limit_within_bounds(ops_acl):
    r = validate_sql(
        "SELECT dt FROM dwd_biz_revenue LIMIT 50",
        ops_acl,
        default_limit=1000,
        max_rows=10000,
    )
    assert r.auto_limit_applied is False
    assert r.auto_limit_truncated is False
    assert r.effective_limit == 50


def test_explicit_limit_oversized_gets_clamped(ops_acl):
    r = validate_sql(
        "SELECT dt FROM dwd_biz_revenue LIMIT 99999",
        ops_acl,
        default_limit=1000,
        max_rows=10000,
    )
    assert r.auto_limit_applied is False
    assert r.auto_limit_truncated is True
    assert r.effective_limit == 10000


def test_non_literal_limit_falls_back_to_default(ops_acl):
    """LIMIT 表达式不是字面量时（罕见但合法），保守降为 default 并标记 truncated。"""
    r = validate_sql(
        "SELECT dt FROM dwd_biz_revenue LIMIT (SELECT 5)",
        ops_acl,
        default_limit=1000,
    )
    assert r.auto_limit_truncated is True
    assert r.effective_limit == 1000
