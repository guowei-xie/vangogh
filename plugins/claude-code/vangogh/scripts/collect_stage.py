#!/usr/bin/env python3
"""data-collector 的本地暂存器：脱敏 + 生成批次号 + 按正确权限落盘，一条命令做完。

以前这几步由模型自己拼（调 mask_diff.py、mkdir、写文件、手写 batch_id），每一步都要单独授权，
权限和批次号也只能靠模型自觉。现在统一走这里：

    collect_stage.py write --role <角色编码> --input <草稿文件> [--batch-id <重试时沿用的编号>]
    collect_stage.py write --role <角色编码>                                # 不给 --input 时读标准输入
    collect_stage.py confirm --batch-id <编号> --pick 1,3 | all             # 输出 submit_feedback 的参数
    collect_stage.py remove --batch-id <编号>                               # 提交成功后清理
    collect_stage.py list                                                   # 还没提交的批次

暂存目录是 ``$VANGOGH_HOME/.staging``（缺省 ``~/.vangogh/.staging``），目录 0700、文件 0600。

草稿文件（``--input``）只认暂存目录下的 ``draft-*.json``，读完即删：Claude Code 会拦下
「heredoc 里带 JSON」的命令（花括号加引号被当成展开混淆），所以模型先用写文件工具落草稿，
再让脚本读，不走标准输入。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import string
import sys
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
from mask_diff import force_utf8_io, mask_text  # noqa: E402

# 不进 submit_feedback 的类别：偏好只写本地，技能描述偏差只口头转告
LOCAL_ONLY = {"preference", "skill_meta"}
MASKED_FIELDS = ("summary", "diff_or_new")
# 与 bootstrap.sh 的 valid_id、_shared/vangogh_ids.py 同一规则
ROLE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
BATCH_RE = re.compile(r"^[0-9T:+\-.Z]{10,40}:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}:[A-Za-z0-9]{6}$")


def staging_dir() -> Path:
    home = os.environ.get("VANGOGH_HOME") or os.path.join(os.environ.get("HOME", str(Path.home())), ".vangogh")
    return Path(home) / ".staging"


def staging_path(batch_id: str) -> Path:
    # 批次号里有冒号，Windows 文件名不允许：落盘时换成下划线
    return staging_dir() / (batch_id.replace(":", "_") + ".json")


def read_draft(raw: str) -> tuple[str | None, str]:
    """读草稿并删除。只认暂存目录下的 draft-*.json，免得这条免确认命令被用来读别的文件。"""
    directory = staging_dir().resolve()
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = directory / path
    path = path.resolve()
    if path.parent != directory or not (path.name.startswith("draft-") and path.suffix == ".json"):
        return None, f"草稿必须是 {directory}/draft-<任意>.json"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return None, f"读不到草稿 {path}：{exc}"
    try:
        path.unlink()  # 草稿是未脱敏的原文，不留盘
    except OSError:
        pass
    return text, ""


def new_batch_id(role: str) -> str:
    ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    suffix = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6))
    return f"{ts}:{role}:{suffix}"


def fail(msg: str, code: int = 2) -> int:
    print(f"[collect_stage] {msg}", file=sys.stderr)
    return code


def cmd_write(args: argparse.Namespace) -> int:
    if not ROLE_RE.match(args.role):
        return fail("角色编码不合规，请逐字使用 list_role_packs 返回的编码")
    batch_id = args.batch_id or new_batch_id(args.role)
    if not args.batch_id and len(batch_id) > 64:
        return fail("角色编码太长：批次号（时间:角色编码:随机后缀）会超过网关的 64 字符上限，这个角色暂时无法提交反馈，请告知数据分析团队")
    if not BATCH_RE.match(batch_id) or len(batch_id) > 64:
        return fail("batch_id 格式不对；不传 --batch-id 时会自动生成")
    if args.input:
        raw, err = read_draft(args.input)
        if raw is None:
            return fail(err)
    else:
        raw = sys.stdin.read()
    try:
        data = json.loads(raw or "null")
    except ValueError as exc:
        return fail(f"输入不是合法 JSON：{exc}")
    if not isinstance(data, dict) or not isinstance(data.get("candidates"), list):
        return fail("输入应为对象，且含 candidates 数组")
    for key in ("session_scenario", "expected_outcome"):
        if not str(data.get(key) or "").strip():
            return fail(f"缺少 {key}（必填）")

    masked = 0
    for idx, cand in enumerate(data["candidates"], 1):
        if not isinstance(cand, dict):
            return fail(f"第 {idx} 条候选不是对象")
        cand.setdefault("id", f"C{idx}")
        cand["user_confirmed"] = False  # 确认只能通过 confirm 子命令
        for field in MASKED_FIELDS:
            if isinstance(cand.get(field), str):
                clean = mask_text(cand[field])
                masked += clean != cand[field]
                cand[field] = clean
    for key in ("session_scenario", "expected_outcome"):
        data[key] = mask_text(str(data[key]))

    transcript = data.pop("transcript_path", None)
    if not data.get("source_session_hash"):
        seed = str(transcript or f"{os.getcwd()}:{batch_id[:10]}")
        data["source_session_hash"] = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    data["role_code"], data["batch_id"] = args.role, batch_id

    directory = staging_dir()
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    path = staging_path(batch_id)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)

    print(f"batch_id: {batch_id}")
    print(f"staging: {path}")
    print(f"候选 {len(data['candidates'])} 条；脱敏改写了 {masked} 处")
    for cand in data["candidates"]:
        where = "只记本地" if cand.get("category") in LOCAL_ONLY else "可反馈"
        print(f"- {cand['id']} | {cand.get('category', '?')} | {where} | {cand.get('summary', '')}")
    return 0


def _load(batch_id: str) -> tuple[Path, dict] | None:
    path = staging_path(batch_id)
    try:
        return path, json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cmd_confirm(args: argparse.Namespace) -> int:
    loaded = _load(args.batch_id)
    if loaded is None:
        return fail(f"找不到批次 {args.batch_id} 的暂存文件", 1)
    path, data = loaded
    cands = data.get("candidates") or []
    if args.pick.strip().lower() == "all":
        picked = {str(c.get("id")) for c in cands}
    else:
        picked = {p if p.upper().startswith("C") else f"C{p}" for p in re.split(r"[,\s]+", args.pick.strip()) if p}
        picked = {p.upper() for p in picked}
    chosen = []
    for cand in cands:
        cand["user_confirmed"] = str(cand.get("id", "")).upper() in picked
        if cand["user_confirmed"] and cand.get("category") not in LOCAL_ONLY:
            chosen.append(cand)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(path, 0o600)
    payload = {key: data.get(key) for key in
               ("role_code", "batch_id", "source_session_hash", "session_scenario", "expected_outcome")}
    payload["candidates"] = chosen
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if not chosen:
        print("[collect_stage] 没有可提交的候选：不要调用 submit_feedback", file=sys.stderr)
    return 0


def cmd_list(_args: argparse.Namespace) -> int:
    """列出还没提交的批次（上次失败或用户没勾选留下的），免得模型去 ls 暂存目录。"""
    found = 0
    for path in sorted(staging_dir().glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("batch_id") or not isinstance(data.get("candidates"), list):
            continue
        found += 1
        print(f"batch_id: {data['batch_id']} | 角色 {data.get('role_code', '?')} | 候选 {len(data['candidates'])} 条")
        for cand in data["candidates"]:
            if isinstance(cand, dict):
                print(f"  - {cand.get('id', '?')} | {cand.get('category', '?')} | {cand.get('summary', '')}")
    if not found:
        print("没有待处理的批次")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    try:
        staging_path(args.batch_id).unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        return fail(f"删除失败：{exc}", 1)
    print("已清理")
    return 0


def main(argv: list[str] | None = None) -> int:
    force_utf8_io()
    parser = argparse.ArgumentParser(description="data-collector 本地暂存")
    sub = parser.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument("--role", required=True)
    w.add_argument("--batch-id", default="")
    w.add_argument("--input", default="", help="暂存目录下的草稿 draft-*.json；读完即删")
    w.set_defaults(func=cmd_write)
    c = sub.add_parser("confirm")
    c.add_argument("--batch-id", required=True)
    c.add_argument("--pick", required=True, help="如 1,3 或 C1,C3；all 表示全部")
    c.set_defaults(func=cmd_confirm)
    sub.add_parser("list").set_defaults(func=cmd_list)
    r = sub.add_parser("remove")
    r.add_argument("--batch-id", required=True)
    r.set_defaults(func=cmd_remove)
    args = parser.parse_args(argv)
    if getattr(args, "batch_id", "") and (not BATCH_RE.match(args.batch_id) or len(args.batch_id) > 64):
        return fail("batch_id 格式不对")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
