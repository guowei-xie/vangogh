from vangogh.common.masking import Masker, default_masker


def test_phone_masked():
    m = default_masker()
    assert m.mask_text("我的电话 13912345678") == "我的电话 ***"


def test_email_masked():
    assert "***@***" in default_masker().mask_text("联系 foo@bar.com")


def test_order_masked():
    assert default_masker().mask_text("订单 ORD202605120001") == "订单 ***"


def test_amount_masked():
    out = default_masker().mask_text("成交 12345 元")
    assert "<amt>" in out


def test_mask_row_with_sensitive_cols():
    m = Masker()
    row = ["foo", "13912345678", 100]
    masked = m.mask_row(row, sensitive_cols={1})
    assert masked[1] == "***"


def test_idcard_masked():
    out = default_masker().mask_text("身份证 110101199001011234")
    assert "***" in out
