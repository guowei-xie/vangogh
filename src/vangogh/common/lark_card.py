"""新反馈审批飞书卡片构建（纯函数，无 IO）。

卡片 JSON 2.0：config.update_multi=true 是回调原地更新与事后 PATCH 的前提。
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

# 逐条决策表单的字段名前缀（cand_{原始下标}）；渲染与回调解析共用此约定
_FORM_FIELD_PREFIX = "cand_"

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


def _callback_button(
    text: str, button_type: str, action: str, fid: int
) -> dict[str, Any]:
    return _button(
        text,
        button_type,
        [{"type": "callback", "value": {"action": action, "feedback_id": fid}}],
    )


def _detail_button(detail_url: str, text: str = "后台查看详情") -> dict[str, Any]:
    return _button(
        text,
        "default",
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


def _resolve_form(candidates: list[dict[str, Any]], fid: int) -> dict[str, Any]:
    """逐条决策表单：每候选一行 checker（勾=采纳，默认全勾，name=cand_{原始下标}），
    提交按钮回调携带 form_value（{cand_i: bool}），由 parse_resolve_form_value 解析。
    checker 需飞书客户端 ≥V7.4。
    """
    rows: list[dict[str, Any]] = [
        {
            "tag": "checker",
            "name": f"{_FORM_FIELD_PREFIX}{i}",
            "checked": True,
            "text": {"tag": "plain_text", "content": _candidate_line(c)},
        }
        for i, c in enumerate(candidates)
    ]
    submit = _callback_button("提交勾选决策（勾=采纳）", "primary", "resolve", fid)
    submit["name"] = "fb_resolve_submit"
    submit["form_action_type"] = "submit"
    rows.append(_button_row([submit]))
    return {"tag": "form", "name": "fb_resolve_form", "elements": rows}


def parse_resolve_form_value(
    form_value: dict[str, Any] | None,
) -> list[dict[str, Any]] | None:
    """把 resolve 表单值（{cand_{i}: bool}）解析为按下标排序的逐条决策。

    与 _resolve_form 是同一 wire 协议的两半：勾选=采纳；客户端可能把 bool
    回传成 "true"/"false" 字符串，统一规整。无任何 cand_* 键（表单值缺失/
    异常）返回 None，由调用方出错误 toast。
    """
    entries: list[tuple[int, Any]] = []
    for key, raw in (form_value or {}).items():
        if not isinstance(key, str) or not key.startswith(_FORM_FIELD_PREFIX):
            continue
        try:
            idx = int(key[len(_FORM_FIELD_PREFIX):])
        except ValueError:
            continue
        entries.append((idx, raw))
    if not entries:
        return None
    entries.sort(key=lambda e: e[0])
    return [
        {
            "candidate_id": None,
            "decision": "accept" if str(raw).lower() == "true" else "reject",
            "reason": None,
        }
        for _, raw in entries
    ]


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
    """构建反馈审批卡片。feedback 为 common.models.Feedback（或同形对象）。

    pending 态多候选（≥2）渲染逐条 checker 表单（勾=采纳）+「全部忽略」按钮；
    单候选保持「采纳/忽略」callback 按钮（value 带 action + feedback_id，
    忽略动作沿用内部标识 reject/rejected，仅对外文案为「忽略」）。
    已处理态按钮区替换为处理人说明，保留详情链接；decision_counts=(采纳数, 总数)
    在部分采纳时给 title 与正文追加「x/y」摘要。
    """
    fid = feedback.id
    candidates = feedback.candidates_json or []
    accepted_n, total_n = decision_counts or (0, 0)
    partial = state == "accepted" and decision_counts is not None and accepted_n < total_n

    if state == "pending":
        # 不带「新」字：退回重审后重建的 pending 卡片复用同一形态
        title = f"📝 反馈待审批 #{fid}"
    elif state == "accepted":
        title = f"✅ 反馈 #{fid} 已采纳"
        if partial:
            title += f"（{accepted_n}/{total_n}）"
    else:
        title = f"⚪ 反馈 #{fid} 已忽略"

    use_form = state == "pending" and len(candidates) >= 2

    elements: list[dict[str, Any]] = [
        _markdown(
            f"**角色包**：{_clip(role_pack_name, 40) or '-'}\n"
            f"**提报人**：{_clip(feedback.user_label, 40) or '-'}\n"
            f"**候选条数**：{len(candidates)}　**提报时间**：{_fmt_time(feedback.created_at)}"
        ),
    ]
    if not use_form:
        # 摘要块与 checker 行信息重复，表单形态下省略
        elements.append(_markdown(f"**候选摘要**\n{_candidates_block(candidates)}"))
    if feedback.session_scenario:
        elements.append(
            _markdown(f"**场景**：{_clip(feedback.session_scenario, _CONTEXT_CLIP)}")
        )
    if feedback.expected_outcome:
        elements.append(
            _markdown(f"**期望**：{_clip(feedback.expected_outcome, _CONTEXT_CLIP)}")
        )
    elements.append({"tag": "hr"})

    if use_form:
        elements.append(_resolve_form(candidates, fid))
        elements.append(
            _button_row(
                [
                    _callback_button("全部忽略", "default", "reject", fid),
                    _detail_button(detail_url, "后台处理（可填忽略原因）"),
                ]
            )
        )
    elif state == "pending":
        elements.append(
            _button_row(
                [
                    _callback_button("采纳", "primary", "accept", fid),
                    _callback_button("忽略", "default", "reject", fid),
                    _detail_button(detail_url),
                ]
            )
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
