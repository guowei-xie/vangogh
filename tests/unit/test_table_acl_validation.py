"""table_acl 写入闸门：白名单形态必须被拒，denied_columns 必须被归一化。

背景：2026-05 把 allowed_columns 从白名单翻转成黑名单后，字段名与语义就相反了。
有人照字面写了一份"允许列清单"，平台静默接受、实际零防护，而且失效方向是
fail-open（写错 = 全列开放）。这组用例把那条路封死。
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from vangogh.admin.schemas import ComposeVersionReq, ReplaceDataAppAclReq, TableAclEntry
from vangogh.admin.services.role_pack_svc import _assert_acl_leaves_columns
from vangogh.common.errors import VangoghError

# --------------------------------------------------------------------------
# allowed_columns：只认 "!列名" 与 "*"
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cols",
    [
        pytest.param(["!id_card"], id="单个禁列"),
        pytest.param(["!id_card", "!phone"], id="多个禁列"),
        pytest.param(["*"], id="历史通配"),
        pytest.param(["*", "!id_card"], id="通配加禁列"),
        pytest.param([], id="空数组-不禁任何列"),
    ],
)
def test_valid_blacklist_forms_accepted(cols):
    assert TableAclEntry(table_name="t", allowed_columns=cols).allowed_columns == cols


@pytest.mark.parametrize(
    ("cols", "kept"),
    [
        pytest.param(["dt", "term"], [], id="正向列清单"),
        pytest.param(["!id_card", "phone"], ["!id_card"], id="禁列里混了正向条目"),
        pytest.param(["..."], [], id="示例占位符原样入库"),
        pytest.param(["dt", "*", "!phone"], ["*", "!phone"], id="保留通配与禁列"),
    ],
)
def test_legacy_allowlist_stripped(cols, kept):
    """白名单残留被剥离而不是报错——它们本来就不生效，剥掉不改变任何行为。

    不报错是刻意的：后台"基于上一版预填"、data_app ACL 读—改—写、存量 manifest 重发
    都会原样回传历史配置，schema 层区分不出"新写错"和"重放存量"。对着一个没碰过这个
    字段的人报 422，拦住的是正常流程而不是错误配置。
    """
    assert TableAclEntry(table_name="t", allowed_columns=cols).allowed_columns == kept


def test_stripping_is_visible_in_the_payload():
    """剥离结果必须肉眼可见——这是取代 422 的那份"教育"。

    提案 diff 里 allowed_columns 变成 []，审核的人能看出这条 ACL 实际没限制任何列。
    """
    e = TableAclEntry(table_name="t", allowed_columns=["user_id", "dt"])
    assert e.model_dump()["allowed_columns"] == []


def test_replaying_stored_manifest_does_not_break():
    """F6 回归点：后台"基于上一版预填 → 提交"不能因为历史残留而失败。

    ComposeVersion.vue 把 manifest 的 table_acl 原样复制进表单，运营点提交时这些条目
    会原路回到 ComposeVersionReq。曾经的 422 会让最常规的发版动作直接失败。
    """
    stored = {
        "version": "2026.09.14.2",
        "system_prompt_code": "x__system_prompt",
        "table_acl": [
            {
                "table_name": "ads_order",
                # 一份 2026-05 之前写的正向列清单，没人碰过
                "allowed_columns": ["dt", "month", "order_cnt", "repurchase_cnt"],
                "row_filter_sql": None,
            }
        ],
    }
    req = ComposeVersionReq(**stored)
    assert req.table_acl[0].allowed_columns == []


# --------------------------------------------------------------------------
# denied_columns：语义正确的输入别名
# --------------------------------------------------------------------------


def test_denied_columns_normalized_to_bang_prefix():
    e = TableAclEntry(table_name="t", denied_columns=["refund_amount", "real_pay"])
    assert e.allowed_columns == ["!refund_amount", "!real_pay"]


def test_denied_columns_tolerates_already_prefixed():
    e = TableAclEntry(table_name="t", denied_columns=["!gmv", "real_pay"])
    assert e.allowed_columns == ["!gmv", "!real_pay"]


def test_denied_columns_not_persisted_as_separate_field():
    """别名只存在于输入侧：存储形态与 manifest round-trip 必须保持不变。"""
    e = TableAclEntry(table_name="t", denied_columns=["gmv"])
    assert "denied_columns" not in e.model_dump()
    assert e.model_dump()["allowed_columns"] == ["!gmv"]


def test_denied_columns_must_be_a_list():
    with pytest.raises(ValidationError, match="必须是列名数组"):
        TableAclEntry(table_name="t", denied_columns="gmv")


def test_conflicting_both_fields_rejected():
    with pytest.raises(ValidationError, match="不能同时给出不同的内容"):
        TableAclEntry(table_name="t", allowed_columns=["!a"], denied_columns=["b"])


def test_both_fields_agreeing_is_fine():
    e = TableAclEntry(table_name="t", allowed_columns=["!gmv"], denied_columns=["gmv"])
    assert e.allowed_columns == ["!gmv"]


# --------------------------------------------------------------------------
# 经由 ComposeVersionReq 的完整路径（提案 revision / apply / UI compose 共用）
# --------------------------------------------------------------------------


def _req(table_acl: list[dict]) -> dict:
    return {
        "version": "2026.09.14.1",
        "system_prompt_code": "x__system_prompt",
        "table_acl": table_acl,
    }


def test_compose_req_strips_legacy_allowlist():
    req = ComposeVersionReq(**_req([{"table_name": "t", "allowed_columns": ["dt", "term"]}]))
    assert req.table_acl[0].allowed_columns == []


def test_compose_req_accepts_denied_columns():
    req = ComposeVersionReq(**_req([{"table_name": "t", "denied_columns": ["gmv"]}]))
    assert req.table_acl[0].allowed_columns == ["!gmv"]


# --------------------------------------------------------------------------
# 禁列不得覆盖全表（否则重写生成的 EXCLUDE 会排空 SELECT 列表）
# --------------------------------------------------------------------------


def test_denying_every_column_is_rejected_at_compose():
    with pytest.raises(VangoghError, match="全部"):
        _assert_acl_leaves_columns("t", {"id", "gmv"}, {"id", "gmv"})


def test_partial_deny_passes():
    _assert_acl_leaves_columns("t", {"id", "gmv"}, {"gmv"})


def test_unregistered_table_metadata_does_not_block():
    """表元数据还没登记列时无从判断，放行——这条闸门只防明确的误配。"""
    _assert_acl_leaves_columns("t", set(), {"gmv"})


# --------------------------------------------------------------------------
# 一张表只能配一条 ACL（重复即拒，不静默去重）
#
# 闸门挂在 TableAclList 这个类型上，所以下面打的是真实边界：两个请求 schema 各自
# 构造一次即触发，compose / 数据应用 PUT / 提案提交都由此继承。
# --------------------------------------------------------------------------


def _app_acl(*names: str) -> ReplaceDataAppAclReq:
    return ReplaceDataAppAclReq(entries=[{"table_name": n} for n in names])


def test_unique_tables_accepted():
    assert len(_app_acl("a", "b", "c").entries) == 3


def test_empty_acl_accepted():
    assert _app_acl().entries == []


def test_duplicate_table_rejected_on_data_app_req():
    with pytest.raises(VangoghError) as exc:
        _app_acl("a", "b", "a")
    assert exc.value.code == "DUPLICATE_TABLE"
    assert exc.value.http_status == 422
    assert exc.value.details == {"tables": ["a"]}


def test_duplicate_table_rejected_on_compose_req():
    """角色包侧同样继承——提案在提交时就被拒，不必拖到 reviewer 点 apply 才炸。"""
    with pytest.raises(VangoghError) as exc:
        ComposeVersionReq(**_req([{"table_name": "t"}, {"table_name": "t"}]))
    assert exc.value.code == "DUPLICATE_TABLE"


def test_duplicate_reports_every_offending_table_once():
    """三次出现的表只报一次，多组重复全部列出——让人一次改完，别挤牙膏。"""
    with pytest.raises(VangoghError) as exc:
        _app_acl("a", "b", "a", "b", "a")
    assert exc.value.details == {"tables": ["a", "b"]}


def test_duplicate_is_not_silently_deduped():
    """为什么是报错而不是去重：条目带禁列与行过滤，去重必然丢掉一条的策略。

    下面两条同表条目一严一松，"后者胜"会丢掉 id_card 的禁令——权限被悄悄放宽，
    失效方向是 fail-open，而且没有任何人会知道。模板白名单那边去重是对的
    （template_code 是无载荷标量，去重零信息损失），两处不一致是有意的。
    """
    with pytest.raises(VangoghError):
        ReplaceDataAppAclReq(
            entries=[
                {"table_name": "t", "denied_columns": ["id_card"]},
                {"table_name": "t"},
            ]
        )
