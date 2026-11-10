#!/usr/bin/env python3
"""把本 skill 会触发的调用写进 Claude Code 的免审清单（``permissions.allow``）。

为什么需要它：运营装完 skill 后，每次盘点资产、每次提交提案，Claude Code 都会弹一次
授权确认——连续弹窗容易让人疲劳点同意或误点拒绝，表现成「装好了却用不顺」。

合并策略（只追加 / 幂等 / 备份 / 拒绝覆盖异常结构）沉在 ``_shared/permissions_allow.py``，
与客户端插件的 ``render_mcp_config.py --target allow-permissions`` 共用一份；
本文件只负责**本 skill 有哪些条目**。

**这是扩权动作**，所以脚本本身不做任何「自动」：SKILL_INSTALL.md 要求 agent 先用
``--dry-run`` 把条目原样列给用户，等用户明确同意后才不带参数执行。

用法：
  python3 scripts/allow_permissions.py --dry-run   # 只打印将要新增的条目，不写盘
  python3 scripts/allow_permissions.py             # 追加缺失条目（需先取得用户同意）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 与 scripts/self_update.py / scripts/vangogh_admin.py 同一套自定位：脚本跑在哪，
# skill 就装在哪。写死 ~/.claude/skills/<name> 会在项目级安装或目录改名时
# 把一条指向不存在路径的规则写进免审清单，而 dry-run 输出看着完全正常。
SKILL_DIR = Path(__file__).resolve().parent.parent
TAG = "[allow_permissions]"

sys.path.insert(0, str(Path(__file__).resolve().parent / "_shared"))
import permissions_allow  # noqa: E402


def build_entries(skill_dir: Path) -> list[str]:
    """本 skill 正常使用会触发、值得进免审清单的条目（保序去重）。

    Bash 规则是字面前缀匹配、且不展开 ``~``，而 SKILL.md 第零步的
    ``python3 "${SKILL_DIR}/scripts/self_update.py"`` 里 ``${SKILL_DIR}`` 由 agent 代入，
    绝对路径与 ``~`` 两种写法都可能出现，所以都登记。
    （agent 若把路径加了引号，前缀仍对不上——那种情况下只是退回弹一次确认，不影响功能。）
    """
    self_update = "scripts/self_update.py"
    return permissions_allow.dedup([
        f"Skill({skill_dir.name})",                # 触发本 skill
        "Bash(python3 -m scripts.vangogh_admin:*)",   # 所有 admin REST 调用（SKILL.md 第二步起）
        f"Bash(python3 {skill_dir}/{self_update}:*)",                        # 第零步版本自检
        f"Bash(python3 ~/.claude/skills/{skill_dir.name}/{self_update}:*)",  # 同上，~ 未展开时
    ])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 vangogh-operate 写进 Claude Code 免审清单")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="只打印将要新增的条目，不写盘（先把条目给用户过目）",
    )
    parser.add_argument("--settings-path", default="", help="settings.json 路径；缺省 ~/.claude/settings.json")
    parser.add_argument("--skill-dir", default="", help=f"本 skill 安装目录；缺省按脚本自身位置解析（{SKILL_DIR}）")
    args = parser.parse_args(argv)

    skill_dir = Path(args.skill_dir) if args.skill_dir else SKILL_DIR
    settings_path = (
        Path(args.settings_path) if args.settings_path else permissions_allow.DEFAULT_SETTINGS_PATH
    )
    added, existing = permissions_allow.merge_allow(
        settings_path, build_entries(skill_dir), args.dry_run, TAG
    )
    permissions_allow.report(settings_path, added, existing, args.dry_run, TAG)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
