from vangogh.common.errors import (
    ForbiddenColumn,
    ForbiddenTable,
    VangoghError,
    TokenInvalid,
)


def test_to_dict_minimal():
    d = VangoghError("X", "m").to_dict()
    assert d == {"code": "X", "message": "m"}


def test_to_dict_with_details():
    d = ForbiddenTable("t", "r").to_dict()
    assert d["code"] == "FORBIDDEN_TABLE"
    assert d["details"] == {"table": "t", "role_code": "r"}


def test_http_status():
    assert TokenInvalid().http_status == 401
    assert ForbiddenColumn("t", "c").http_status == 403
