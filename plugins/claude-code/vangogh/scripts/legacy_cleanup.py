#!/usr/bin/env python3
"""清理旧版客户端留下的东西（会话启动钩子调用；只挪认得出是 vangogh 生成的）。

1. 当前项目里的旧角色技能 ``.claude/skills/<角色编码>/`` 和旧版反馈采集代理
   ``.claude/agents/data-collector.md``：挪进 ``~/.vangogh/legacy-trash/<日期>/<项目名>/``，
   不直接删，30 天内都能找回；30 天后自动清掉。
   认定条件（全部满足才挪）：目录名是这台机器下发过的角色编码；有 SKILL.md 和 references/；
   SKILL.md 的 name 等于目录名，且含生成器写的「## Role Pack References」段。用户自己写的技能
   不会同时满足这些条件。
2. ``~/.claude/settings.json`` 里旧版写入的明文 token（只做一次）：删掉 vangogh 连接条目，
   安装器留下的 settings.json.bak.* 里的 token 抹成 ***（实现在 render_mcp_config.py）。

返回给模型看的一句话（让它在回复开头告诉用户挪了什么、挪到哪）；什么都没做就返回空串。
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import time
from pathlib import Path

TRASH_KEEP_DAYS = 30
TOKEN_CLEANUP_MARK = ".done-token-cleanup-v1"
_SKILL_MARK = "## Role Pack References"
_NAME_RE = re.compile(r"^name:\s*(\S+)\s*$", re.M)


def _project_slug(project_dir: Path) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(project_dir)).strip("-")
    return slug[-80:] or "project"


def _is_legacy_role_skill(path: Path, known: set[str]) -> bool:
    if path.name not in known or not path.is_dir() or path.is_symlink():
        return False
    skill_md = path / "SKILL.md"
    if not skill_md.is_file() or not (path / "references").is_dir():
        return False
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    match = _NAME_RE.search(text[:500])
    return bool(match and match.group(1) == path.name and _SKILL_MARK in text)


def _is_legacy_collector(path: Path) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:4000]
    except OSError:
        return False
    return "name: data-collector" in head and "submit_feedback" in head and "vangogh" in head


def _move(src: Path, dest_root: Path) -> Path:
    dest = dest_root / src.name
    n = 1
    while dest.exists():
        dest = dest_root / f"{src.name}.{n}"
        n += 1
    dest_root.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    return dest


def move_legacy_project_files(project_dir: Path, vangogh_home: Path, known: set[str], plugin_dir: Path | None) -> list[str]:
    claude_dir = project_dir / ".claude"
    if not claude_dir.is_dir():
        return []
    # 插件目录、VANGOGH_HOME 本身不当项目处理
    resolved = claude_dir.resolve()
    for guard in (plugin_dir, vangogh_home):
        if guard is not None and (resolved == guard.resolve() or guard.resolve() in resolved.parents):
            return []
    # 项目目录就是主目录时，<项目>/.claude 其实是用户的全局配置目录：那里的技能和代理是用户自己的。
    for global_dir in (os.environ.get("CLAUDE_CONFIG_DIR"), Path.home() / ".claude"):
        try:
            if global_dir and resolved == Path(global_dir).resolve():
                return []
        except OSError:
            continue
    trash = vangogh_home / "legacy-trash" / time.strftime("%Y%m%d") / _project_slug(project_dir)
    moved: list[str] = []
    skills = claude_dir / "skills"
    if skills.is_dir():
        for child in sorted(skills.iterdir()):
            if _is_legacy_role_skill(child, known):
                try:
                    _move(child, trash / "skills")
                    moved.append(f".claude/skills/{child.name}")
                except OSError as exc:
                    sys.stderr.write(f"[vangogh] 挪走旧角色技能 {child} 失败：{exc}\n")
    collector = claude_dir / "agents" / "data-collector.md"
    if _is_legacy_collector(collector):
        try:
            _move(collector, trash / "agents")
            moved.append(".claude/agents/data-collector.md")
        except OSError as exc:
            sys.stderr.write(f"[vangogh] 挪走旧反馈采集代理失败：{exc}\n")
    if moved:
        sys.stderr.write(f"[vangogh] 已把 {len(moved)} 个旧副本挪到 {trash}\n")
    return [f"{project_dir} 下的 " + "、".join(moved) + f" → {trash}"] if moved else []


def prune_trash(vangogh_home: Path) -> None:
    root = vangogh_home / "legacy-trash"
    if not root.is_dir():
        return
    cutoff = time.strftime("%Y%m%d", time.localtime(time.time() - TRASH_KEEP_DAYS * 86400))
    for child in root.iterdir():
        if child.is_dir() and re.fullmatch(r"\d{8}", child.name) and child.name < cutoff:
            shutil.rmtree(child, ignore_errors=True)


def cleanup_settings_token_once(vangogh_home: Path, settings_path: Path) -> list[str]:
    mark = vangogh_home / TOKEN_CLEANUP_MARK
    if mark.exists():
        return []
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from render_mcp_config import cleanup_legacy_token  # type: ignore

        done = cleanup_legacy_token(settings_path)
    except (OSError, SystemExit, ImportError) as exc:
        sys.stderr.write(f"[vangogh] 清理 settings.json 里的旧 token 失败：{exc}\n")
        return []
    try:
        mark.write_text(time.strftime("%Y-%m-%dT%H:%M:%S") + "\n", encoding="utf-8")
    except OSError:
        pass
    return done


def run(project_dir: Path, vangogh_home: Path, plugin_dir: Path | None, settings_path: Path, known: set[str]) -> str:
    lines: list[str] = []
    moved = move_legacy_project_files(project_dir, vangogh_home, known, plugin_dir)
    lines += moved
    lines += cleanup_settings_token_once(vangogh_home, settings_path)
    prune_trash(vangogh_home)
    if not lines:
        return ""
    return (
        "vangogh 已清理旧版客户端留下的副本（角色技能现在统一在插件目录，token 不再写进配置文件）："
        + "；".join(lines)
        + ("。挪走的文件 30 天内可以从回收目录找回。" if moved else "。")
    )
