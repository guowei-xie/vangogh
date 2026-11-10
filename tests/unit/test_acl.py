from vangogh.common.sql_guard import RoleACL


def test_table_allowed():
    a = RoleACL(role_code="x", allowed_tables={"t1": ["a"]})
    assert a.table_allowed("t1")
    assert not a.table_allowed("t2")


def test_column_allowed_default_all():
    # 黑名单语义：授权了表即默认可查全部列（正向枚举不再限制）
    a = RoleACL(role_code="x", allowed_tables={"t1": ["a", "b"]})
    assert a.column_allowed("t1", "a")
    assert a.column_allowed("t1", "c")  # 未枚举的列也放行
    assert not a.column_allowed("t2", "a")  # 未授权的表仍拒绝


def test_column_allowed_wildcard():
    a = RoleACL(role_code="x", allowed_tables={"t1": ["*"]})
    assert a.column_allowed("t1", "anything")


def test_column_denied_blocklist():
    # 仅 "!col" 条目构成禁列
    a = RoleACL(role_code="x", allowed_tables={"t1": ["*", "!secret"]})
    assert a.column_allowed("t1", "anything")
    assert not a.column_allowed("t1", "secret")
    assert a.denied_columns("t1") == {"secret"}
