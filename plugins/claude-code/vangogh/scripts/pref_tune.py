#!/usr/bin/env python3
"""个人偏好梳理（/vangogh:prefs-tune）的素材与状态。

子命令：
    context [--mode init|review|suggest]   当前偏好、开关、角色清单、建议走哪种流程
    usage [--days N]                       服务端「我的使用摘要」（get_usage_digest），旧服务端自动降级
    transcripts [--days N]                 本机 Claude Code 会话里用户亲手输入的话（只看用过 vangogh 的会话）
    reminder [--consume]                   会话启动时要不要提醒用户梳理（空 = 不提醒）
    mark-tuned                             记一次「已梳理」
    enable | disable                       个人偏好总开关

只读素材、只写 preferences.tune.json；偏好正文的写入一律走 sync_pref.py set。
usage / transcripts 的输出只给本机模型看，用来提炼候选，不写进偏好原文、不上报。

放在 Claude Code 插件里而不是 _shared：命令名、会话记录格式、角色技能路径都是这一端特有的。

环境变量：VANGOGH_HOME、VANGOGH_GATEWAY_URL、VANGOGH_PLUGIN_ROOT、CLAUDE_CONFIG_DIR
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
for _shared in (_HERE / "_shared", _HERE.parent.parent.parent.parent / "plugins" / "_shared"):
    if (_shared / "sync_pref.py").is_file():
        sys.path.insert(0, str(_shared))
        break

import sync_pref  # type: ignore  # noqa: E402
from list_cached_roles import iter_cached_packs  # type: ignore  # noqa: E402
from mask_diff import mask_text as _mask  # type: ignore  # noqa: E402
from role_skills import skill_dir_name  # type: ignore  # noqa: E402
from vangogh_mcp_naming import MCP_TOOL_NAME_RE  # type: ignore  # noqa: E402

try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

COMMAND = "/vangogh:prefs-tune"
REMIND_EVERY_DAYS = 7
EMPTY_REMIND_MAX = 3            # 偏好一直为空的人最多提醒几次
NEAR_LIMIT_RATIO = 0.8          # 字数超过上限的这个比例就建议梳理
APPENDED_BLOCKS_MIN = 5         # 自动追加块攒到这么多就建议梳理

DEFAULT_DAYS = 30
# 实测 30 天 280 个会话文件、1.9GB 扫一遍约 4 秒；上限只为兜住异常大的目录
TRANSCRIPT_MAX_FILES = 400
TRANSCRIPT_MAX_BYTES = 3 * 1024 * 1024 * 1024
TRANSCRIPT_ITEM_CHARS = 300
TRANSCRIPT_TOTAL_CHARS = 6000
USAGE_SQL_CHARS = 600

_TOOL_USE_RE = re.compile(rb'"name"\s*:\s*"(mcp__[A-Za-z0-9_-]*vangogh__[a-z0-9_]+)"')
_COMMAND_NAME_RE = re.compile(r"<command-name>\s*/?([^<\s]+)\s*</command-name>")
_COMMAND_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.S)
_REMINDER_BLOCK_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
# 不是用户亲手输入的包装：命令回显、本地命令输出、系统提醒、后台任务通知、中断标记
_WRAPPER_PREFIXES = (
    "<command-name>", "<command-message>", "<local-command", "<system-reminder>",
    "<task-notification>", "<user-prompt-submit-hook>", "[Request interrupted", "Caveat:",
    "<bash-input>", "<bash-stdout>", "<bash-stderr>",
)
# 参数是用户对取数的描述的命令；其余命令的参数不是「说过的话」（token-set 的参数就是 token，绝不能读出来）
_SPEECH_COMMANDS = ("vangogh:ask", "vangogh:prefs-edit")


# ---- 基础 ----------------------------------------------------------------------

def _home() -> Path:
    return sync_pref._paths()["home"]


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()  # noqa: UP017 - 系统 python3 可能 <3.11


def _parse_ts(value: Any) -> datetime | None:
    try:
        ts = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo else ts.astimezone()


def _write_state(home: Path, **changes: Any) -> None:
    state = {**sync_pref.read_tune_state(home), **changes}
    sync_pref._atomic_write(home / sync_pref.TUNE_STATE, json.dumps(state, ensure_ascii=False, indent=2))


def switch_label(state: dict[str, Any]) -> str:
    enabled = state.get("enabled")
    return "关闭" if enabled is False else "开启" if enabled is True else "未决定"


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---- context -------------------------------------------------------------------

def _section_titles(content: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"^##\s+(.+)$", content, re.M)]


def _roles(home: Path) -> list[dict[str, str]]:
    plugin_root = Path(
        os.environ.get("VANGOGH_PLUGIN_ROOT") or os.environ.get("CLAUDE_PLUGIN_ROOT") or _HERE.parent
    )
    out = []
    for pack in iter_cached_packs(str(home / "cache")):
        skill = plugin_root / "skills" / skill_dir_name(pack["role"])
        out.append({
            "role": pack["role"],
            "desc": _clip(str(pack.get("description") or pack.get("name") or ""), 60),
            "skill": str(skill) if skill.is_dir() else "",
        })
    return out


def cmd_context(args: argparse.Namespace) -> int:
    p = sync_pref._paths()
    home = p["home"]
    state = sync_pref.read_tune_state(home)
    content = sync_pref._read_text(p["pref"])
    effective = sync_pref.injectable(content)
    empty = not effective
    switch = switch_label(state)
    titles = Counter(_section_titles(effective))
    dup = [t for t, n in titles.items() if n > 1]
    diverged = sync_pref.has_divergence(home)

    requested = args.mode
    if switch == "关闭":
        mode = "disabled"
    elif empty and requested in ("", "review"):
        mode = "init"  # 没内容可梳理
    else:
        mode = requested or "review+suggest"

    print("# 偏好梳理上下文")
    print(f"开关：{switch}")
    print(f"偏好文件：{p['pref']}")
    print(f"字数：{len(content.strip())} / {sync_pref.PREF_MAX_CHARS}（去掉示例行与标记后 {len(effective)} 字）")
    print("内容：" + ("空（没写过，或只有默认模板）" if empty else "已有内容"))
    print(f"data-collector 自动追加块：{sync_pref.count_appended_blocks(content)} 个")
    print("重名小节：" + ("、".join(dup) if dup else "无"))
    print("未解决的本机 / 服务端分歧：" + ("有" if diverged else "无"))
    last = state.get("last_tuned_at")
    print("上次梳理：" + (str(last) if last else "从未"))
    print(f"本次流程：{mode}" + (f"（用户指定 {requested}）" if requested else "（按现状自动选择）"))

    roles = _roles(home)
    print("\n## 已有角色")
    if not roles:
        print("（本机没有角色缓存；访谈时只问通用的输出习惯与禁忌）")
    for r in roles:
        line = f"- {r['role']}" + (f"：{r['desc']}" if r["desc"] else "")
        if r["skill"]:
            line += f"｜口径与维度见 {r['skill']}/references/metrics.md、tables.md"
        print(line)

    print("\n## 当前全文")
    print(content.rstrip() if content.strip() else "（空）")
    return 0


# ---- usage ---------------------------------------------------------------------

def cmd_usage(args: argparse.Namespace) -> int:
    status, resp = sync_pref._call("get_usage_digest", {"days": args.days}, timeout=15.0)
    code = sync_pref._err_code(resp)
    print("# 使用摘要（服务端）")
    if status == 0:
        reason = f"连不上网关或没有 token（{code or 'NETWORK_ERROR'}）"
    elif status == 404 or code == "TOOL_NOT_FOUND":
        reason = "服务端还不支持使用摘要"
    elif status in (401, 403):
        reason = "token 无效或已过期（可运行 /vangogh:doctor 检查）"
    elif status >= 400:
        reason = f"网关返回 HTTP {status} {code}"
    else:
        reason = ""
    if reason:
        print(f"不可用：{reason}。跳过这项素材，继续用其它素材。")
        return 0

    total = int(resp.get("total_calls") or 0)
    print(f"最近 {resp.get('days', args.days)} 天成功取数 {total} 次"
          + (f"（记录较多，只统计了最近 {resp.get('scan_limit', total)} 次）" if resp.get("capped") else ""))
    if not total:
        print("这段时间没有取数记录，没有可挖掘的使用习惯。")
        return 0

    def table(title: str, items: Any, key: str) -> None:
        rows = [it for it in (items or []) if isinstance(it, dict)]
        if rows:
            print(f"\n## {title}")
            for it in rows:
                print(f"- {it.get(key)}：{it.get('calls')} 次")

    table("按角色", resp.get("by_role"), "role_code")
    table("按表", resp.get("by_table"), "table")
    templates = [it for it in (resp.get("by_template") or []) if isinstance(it, dict)]
    if templates:
        print("\n## 按 SQL 模板")
        for it in templates:
            line = f"- {it.get('template_code')}：{it.get('calls')} 次"
            params = it.get("top_params") or {}
            if isinstance(params, dict) and params:
                parts = []
                for name, values in params.items():
                    shown = "、".join(f"{v.get('value')}×{v.get('calls')}" for v in values if isinstance(v, dict))
                    parts.append(f"{name}={shown}")
                line += "；常用参数 " + "；".join(parts)
            print(_mask(line))
    samples = [it for it in (resp.get("sql_samples") or []) if isinstance(it, dict)]
    if samples:
        print(f"\n## 近期 SQL 样本（去重后共 {resp.get('distinct_sql', len(samples))} 条，列出 {len(samples)} 条）")
        print("只用来看反复出现的过滤条件、分组维度和时间粒度；不要把 SQL 原文写进偏好。")
        for it in samples:
            head = f"- ×{it.get('count')}｜{it.get('role_code') or '-'}｜{str(it.get('last_ts') or '')[:10]}"
            print(head + "\n  " + _mask(_clip(str(it.get("sql") or ""), USAGE_SQL_CHARS)))
    return 0


# ---- transcripts ---------------------------------------------------------------

def _projects_dir() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
    return Path(base) / "projects"


def _user_text(obj: dict[str, Any]) -> str:
    """一行会话记录里用户亲手输入的话；不是亲手输入的返回空串。"""
    if obj.get("type") != "user" or "toolUseResult" in obj:
        return ""
    if any(obj.get(flag) for flag in ("isMeta", "isSidechain", "isCompactSummary")):
        return ""
    origin = obj.get("origin")
    if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
        return ""
    if obj.get("promptSource") == "suggestion_accepted":
        return ""
    message = obj.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return ""
        content = "\n".join(
            str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        )
    if not isinstance(content, str):
        return ""
    text = content.strip()
    name = _COMMAND_NAME_RE.search(text)
    if name:
        # 斜杠命令：只留白名单命令后面跟的那句话（如 /vangogh:ask <问题>）
        if name.group(1) not in _SPEECH_COMMANDS:
            return ""
        args = _COMMAND_ARGS_RE.search(text)
        return args.group(1).strip() if args else ""
    text = _REMINDER_BLOCK_RE.sub("", text).strip()
    if not text or text.startswith(_WRAPPER_PREFIXES):
        return ""
    return text


def _scan_session(path: Path) -> tuple[bool, list[str]]:
    """流式读一个会话文件：是否调过 vangogh 工具、用户说过的话。"""
    used, texts = False, []
    try:
        # 按字节读：会话文件合计可达几个 GB，只有要解析的那几行才值得解码
        with open(path, "rb") as handle:
            for line in handle:
                if not used and b"vangogh__" in line:
                    used = any(
                        MCP_TOOL_NAME_RE.match(m.group(1).decode("ascii")) for m in _TOOL_USE_RE.finditer(line)
                    )
                # 先做便宜的子串判断再解析：工具结果行可达上百 KB
                if b'"user"' not in line or b'"tool_result"' in line or b'"toolUseResult"' in line:
                    continue
                try:
                    obj = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(obj, dict):
                    text = _user_text(obj)
                    if text:
                        texts.append(text)
    except OSError:
        return False, []
    return used, texts


def collect_transcripts(days: int, projects: Path | None = None) -> tuple[list[tuple[str, str]], dict[str, int]]:
    """近 N 天、用过 vangogh 的会话里用户说过的话：[(日期, 文本)]，新的在前。"""
    projects = projects or _projects_dir()
    cutoff = time.time() - days * 86400
    files = []
    for path in projects.glob("*/*.jsonl"):  # 只扫一层：子代理记录在更深的 subagents/ 下
        try:
            stat = path.stat()
        except OSError:
            continue
        if stat.st_mtime >= cutoff:
            files.append((stat.st_mtime, stat.st_size, path))
    files.sort(reverse=True)

    stats = {"files": 0, "sessions": 0, "skipped": 0}
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    budget, size = TRANSCRIPT_TOTAL_CHARS, 0
    for mtime, fsize, path in files:
        if stats["files"] >= TRANSCRIPT_MAX_FILES or size + fsize > TRANSCRIPT_MAX_BYTES:
            stats["skipped"] += 1
            continue
        if budget < 4:  # 字数预算用完：更早的会话不用再读
            break
        stats["files"] += 1
        size += fsize
        used, texts = _scan_session(path)
        if not used:
            continue
        stats["sessions"] += 1
        day = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
        for text in texts:
            text = _mask(_clip(text, TRANSCRIPT_ITEM_CHARS))
            if len(text) < 4 or text in seen or len(text) > budget:
                continue
            seen.add(text)
            budget -= len(text)
            items.append((day, text))
    return items, stats


def cmd_transcripts(args: argparse.Namespace) -> int:
    print("# 本机会话里你说过的话")
    try:
        items, stats = collect_transcripts(args.days)
    except Exception as exc:  # noqa: BLE001 - 会话记录是 Claude Code 的内部格式，读不了就当没有
        print(f"不可用：读取会话记录失败（{type(exc).__name__}）。跳过这项素材，继续用其它素材。")
        return 0
    print(f"范围：最近 {args.days} 天、用过 vangogh 取数的 {stats['sessions']} 个会话"
          f"（扫描 {stats['files']} 个文件" + (f"，另有 {stats['skipped']} 个超出上限未读" if stats["skipped"] else "") + "）")
    if not items:
        print("没有找到可用的内容。")
        return 0
    print("只用来找用户反复提出的要求和纠正；不要把原话写进偏好，也不要上报。")
    for day, text in items:
        print(f"- [{day}] {text}")
    return 0


# ---- reminder / state ----------------------------------------------------------

def reminder_text(home: Path, consume: bool = False, now: datetime | None = None) -> str:
    """会话启动时注入的一句提醒；不需要提醒时返回空串。

    consume=True 才记「提醒过了」。压缩 / 清屏后的重注入不该提醒，由调用方决定不调用。
    """
    state = sync_pref.read_tune_state(home)
    if state.get("enabled") is False:
        return ""
    now = now or _now()
    last = _parse_ts(state.get("last_reminded_at"))
    if last and now - last < timedelta(days=REMIND_EVERY_DAYS):
        return ""
    content = sync_pref._read_text(home / "preferences.md")
    chars = len(content.strip())
    blocks = sync_pref.count_appended_blocks(content)
    empty = not sync_pref.injectable(content)
    empty_count = int(state.get("empty_remind_count") or 0)

    if empty:
        if empty_count >= EMPTY_REMIND_MAX:
            return ""
        body = (
            "用户还没有设置个人偏好。回答完本轮问题后，在回复结尾用一句话告诉用户："
            f"运行 `{COMMAND}` 回答几道选择题就能建立个人偏好（默认口径、常用维度、输出习惯），"
            f"不需要的话运行 `{COMMAND} off` 关闭，之后不再提醒。"
        )
    elif chars > sync_pref.PREF_MAX_CHARS * NEAR_LIMIT_RATIO:
        body = (
            f"用户的个人偏好已有 {chars} 字，接近 {sync_pref.PREF_MAX_CHARS} 字上限，超出部分不会生效。"
            f"回答完本轮问题后，在回复结尾用一句话建议用户运行 `{COMMAND}` 梳理精简。"
        )
    elif blocks >= APPENDED_BLOCKS_MIN:
        body = (
            f"用户的个人偏好里有 {blocks} 条自动记录的内容还没整理过，可能有重复或过时的。"
            f"回答完本轮问题后，在回复结尾用一句话建议用户运行 `{COMMAND}` 梳理确认。"
        )
    else:
        return ""
    if consume:
        changes: dict[str, Any] = {"last_reminded_at": now.isoformat(timespec="seconds")}
        if empty:
            changes["empty_remind_count"] = empty_count + 1
        try:
            _write_state(home, **changes)
        except OSError:
            pass
    return "## 个人偏好提醒\n" + body


def cmd_reminder(args: argparse.Namespace) -> int:
    text = reminder_text(_home(), consume=args.consume)
    if text:
        print(text)
    return 0


def cmd_mark_tuned(_args: argparse.Namespace) -> int:
    now = _now().isoformat(timespec="seconds")
    # 梳理完等于用户已经在用偏好：把「未决定」落成开启，也顺延一次提醒
    _write_state(_home(), last_tuned_at=now, last_reminded_at=now, enabled=True)
    print(f"[prefs-tune] 已记录本次梳理（{now}）")
    return 0


def cmd_enable(_args: argparse.Namespace) -> int:
    _write_state(_home(), enabled=True)
    print("[prefs-tune] 个人偏好：开启。新开的会话起会加载偏好并恢复同步。")
    return 0


def cmd_disable(_args: argparse.Namespace) -> int:
    home = _home()
    _write_state(home, enabled=False)
    print(
        "[prefs-tune] 个人偏好：关闭。新开的会话起不再加载偏好、不再自动记录、不再提醒、不再同步；"
        f"已有内容保留在 {home / 'preferences.md'}，运行 {COMMAND} on 可重新开启。"
    )
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pref_tune")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ctx = sub.add_parser("context")
    ctx.add_argument("--mode", default="", choices=("", "init", "review", "suggest"))
    ctx.set_defaults(func=cmd_context)
    for name, func in (("usage", cmd_usage), ("transcripts", cmd_transcripts)):
        cmd = sub.add_parser(name)
        cmd.add_argument("--days", type=int, default=DEFAULT_DAYS, choices=range(1, 91), metavar="1-90")
        cmd.set_defaults(func=func)
    rem = sub.add_parser("reminder")
    rem.add_argument("--consume", action="store_true")
    rem.set_defaults(func=cmd_reminder)
    sub.add_parser("mark-tuned").set_defaults(func=cmd_mark_tuned)
    sub.add_parser("enable").set_defaults(func=cmd_enable)
    sub.add_parser("disable").set_defaults(func=cmd_disable)
    return parser


def main(argv: list[str]) -> int:
    force_utf8_io()
    args = _build_parser().parse_args(argv[1:])
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
