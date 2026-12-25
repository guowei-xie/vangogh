"""新反馈通知飞书卡片构建（纯函数，无 IO）。

卡片只做通知：展示反馈基本内容 + 跳转后台处理的入口，不承载审批交互
（审批只在后台网页完成）。后台处理/退回后由 feedback_approval_svc 把已发卡片
PATCH 成对应状态形态。
卡片 JSON 2.0：config.update_multi=true 是事后 PATCH 的前提。
所有自由文本统一 _clip 截断，防 candidates_json 超长内容撑爆卡片（content 上限 30KB）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

_MAX_CANDIDATES = 3
_CANDIDATE_CLIP = 60
_CONTEXT_CLIP = 150

_HEADER_TEMPLATE = {"pending": "blue", "accepted": "green", "rejected": "grey"}
_CHANNEL_LABEL = {"admin_web": "后台网页", "lark_card": "飞书卡片"}

CardState = Literal["pending", "accepted", "rejected"]


def _clip(s: str | None, n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _fmt_time(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M") if dt else "-"


def _markdown(content: str) -> dict[str, Any]:
    return {"tag": "markdown", "content": content}


def _button(
    text: str,
    button_type: str,
    behaviors: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": text},
        "type": button_type,
        "width": "default",
        "behaviors": behaviors,
    }


def _button_row(buttons: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "tag": "column_set",
        "columns": [
            {"tag": "column", "width": "auto", "elements": [b]} for b in buttons
        ],
    }


def _candidate_line(c: dict[str, Any]) -> str:
    category = _clip(str(c.get("category") or "-"), 24)
    summary = _clip(str(c.get("summary") or ""), _CANDIDATE_CLIP)
    return f"[{category}] {summary}"


def _candidates_block(candidates: list[dict[str, Any]]) -> str:
    lines = [f"• {_candidate_line(c)}" for c in candidates[:_MAX_CANDIDATES]]
    if len(candidates) > _MAX_CANDIDATES:
        lines.append(f"…等 {len(candidates)} 条")
    return "\n".join(lines) if lines else "（无候选内容）"


def _detail_button(
    detail_url: str, text: str = "后台查看详情", button_type: str = "default"
) -> dict[str, Any]:
    return _button(
        text,
        button_type,
        [
            {
                "type": "open_url",
                "default_url": detail_url,
                "pc_url": detail_url,
                "ios_url": detail_url,
                "android_url": detail_url,
            }
        ],
    )


def build_feedback_card(
    *,
    feedback: Any,
    role_pack_name: str | None,
    detail_url: str,
    state: CardState,
    handled_by: str | None = None,
    handled_at: datetime | None = None,
    channel: str | None = None,
    decision_counts: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """构建反馈通知卡片。feedback 为 common.models.Feedback（或同形对象）。

    pending 态只放一个「去后台处理」跳转按钮，无任何回调交互；
    已处理态展示处理人说明 + 详情链接；decision_counts=(采纳数, 总数)
    在部分采纳时给 title 与正文追加「x/y」摘要。
    """
    fid = feedback.id
    candidates = feedback.candidates_json or []
    accepted_n, total_n = decision_counts or (0, 0)
    partial = state == "accepted" and decision_counts is not None and accepted_n < total_n

    if state == "pending":
        # 不带「新」字：退回重审后重建的 pending 卡片复用同一形态
        title = f"📝 反馈待处理 #{fid}"
    elif state == "accepted":
        title = f"✅ 反馈 #{fid} 已采纳"
        if partial:
            title += f"（{accepted_n}/{total_n}）"
    else:
        title = f"⚪ 反馈 #{fid} 已忽略"

    elements: list[dict[str, Any]] = [
        _markdown(
            f"**角色包**：{_clip(role_pack_name, 40) or '-'}\n"
            f"**提报人**：{_clip(feedback.user_label, 40) or '-'}\n"
            f"**候选条数**：{len(candidates)}　**提报时间**：{_fmt_time(feedback.created_at)}"
        ),
        _markdown(f"**候选摘要**\n{_candidates_block(candidates)}"),
    ]
    if feedback.session_scenario:
        elements.append(
            _markdown(f"**场景**：{_clip(feedback.session_scenario, _CONTEXT_CLIP)}")
        )
    if feedback.expected_outcome:
        elements.append(
            _markdown(f"**期望**：{_clip(feedback.expected_outcome, _CONTEXT_CLIP)}")
        )
    elements.append({"tag": "hr"})

    if state == "pending":
        elements.append(
            _button_row([_detail_button(detail_url, "去后台处理", "primary")])
        )
    else:
        channel_label = _CHANNEL_LABEL.get(channel or "", channel or "-")
        elements.append(
            _markdown(
                f"已由 **{_clip(handled_by, 40) or '-'}** 于 {_fmt_time(handled_at)} "
                f"处理（{channel_label}）"
            )
        )
        if partial:
            elements.append(
                _markdown(f"采纳 {accepted_n} 条 · 忽略 {total_n - accepted_n} 条")
            )
        elements.append(_button_row([_detail_button(detail_url)]))

    return {
        "schema": "2.0",
        "config": {"update_multi": True, "wide_screen_mode": True},
        "header": {
            "template": _HEADER_TEMPLATE[state],
            "title": {"tag": "plain_text", "content": title},
        },
        "body": {"direction": "vertical", "elements": elements},
    }
