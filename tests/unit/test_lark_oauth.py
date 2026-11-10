"""vangogh.admin.services.lark_oauth_svc：state 自签验签 + 开放重定向防护。"""
from __future__ import annotations

import pytest

from vangogh.admin.services import lark_oauth_svc as svc
from vangogh.common.errors import VangoghError

SECRET = "app-secret-xyz"


def test_state_roundtrip():
    state = svc._make_state("/dashboard", SECRET)
    assert svc.verify_state(state, SECRET) == "/dashboard"


def test_state_tampered_signature_rejected():
    state = svc._make_state("/dashboard", SECRET)
    payload, _sig = state.split(".", 1)
    with pytest.raises(VangoghError) as ei:
        svc.verify_state(f"{payload}.deadbeef", SECRET)
    assert ei.value.code == "LARK_STATE_INVALID"


def test_state_wrong_secret_rejected():
    state = svc._make_state("/dashboard", SECRET)
    with pytest.raises(VangoghError):
        svc.verify_state(state, "other-secret")


def test_state_malformed_rejected():
    with pytest.raises(VangoghError):
        svc.verify_state("no-dot-here", SECRET)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("/dashboard", "/dashboard"),
        ("/admin/tokens", "/admin/tokens"),
        ("//evil.com", "/admin"),  # 协议相对 URL → 挡回站内
        ("https://evil.com", "/admin"),
        ("", "/admin"),
        (None, "/admin"),
    ],
)
def test_safe_redirect(raw, expected):
    assert svc._safe_redirect(raw) == expected


def test_open_redirect_blocked_through_state():
    """即使 state 里塞了外站地址，验签后也只回站内。"""
    state = svc._make_state("//evil.com/steal", SECRET)
    assert svc.verify_state(state, SECRET) == "/admin"
