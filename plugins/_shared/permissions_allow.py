"""Claude Code 免审清单（``~/.claude/settings.json`` 的 ``permissions.allow``）的合并器。

为什么要有这个模块：装完插件 / 运营 skill 后，用户每一次取数、每一次触发角色、每一次盘点
资产都会被弹一次授权确认——连续弹窗要么让人疲劳点同意（确认失去意义），要么被误点拒绝并
理解成「装好了却用不了」。把各端会触发的调用一次性登记进免审清单即可解决。

客户端插件与运营 skill 是两个独立发布物，各自的**条目清单**不同（一个是 MCP server + 角色
skill，一个是 admin 脚本），但「怎么安全地改 settings.json」这套策略完全相同，所以沉在这里：

- **只追加、不删改**：用户手工加过的规则、其它插件的规则、``deny`` 等其它字段原样保留；
  唯一的例外是 ``replace_allow``：把本端旧版写过的**更宽**的规则换成更窄的规则（收权，
  不是扩权），只删调用方点名的旧条目；
- **幂等**：重复执行不写重复条目；
- 写盘前备份成 ``settings.json.bak.<时间戳>``；
- ``permissions`` / ``permissions.allow`` 结构异常时**拒绝覆盖**，不写半成品。

**扩权不静默发生**：本模块只提供机制，不提供「自动」。两端的安装说明都要求先 ``--dry-run``
把条目原样列给用户、征得同意后才写；安装器不调用，``doctor --fix`` 也不自动补写。

``report()`` 的人类可读输出**不是脚本间契约**——doctor 之类的调用方要判「缺几条」，
请用 ``merge_allow()`` 的返回值或调用方自己的 ``--list-missing`` 之类的机器可读出口。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Iterable

DEFAULT_SETTINGS_PATH = Path.home() / ".claude" / "settings.json"


def dedup(entries: Iterable[str]) -> list[str]:
    """保序去重（条目顺序对人类可读性有意义，不能用 set）。"""
    return list(dict.fromkeys(entries))


def load_settings(settings_path: Path, tag: str) -> dict:
    """读 settings.json（缺文件→空对象）；损坏或顶层非对象时拒绝覆盖。"""
    if not settings_path.is_file():
        return {}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8")) or {}
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"{tag} settings.json 解析失败，拒绝覆盖：{exc}")
    if not isinstance(data, dict):
        raise SystemExit(f"{tag} settings.json 顶层不是对象，拒绝覆盖")
    return data


def backup_settings(settings_path: Path) -> None:
    """写前备份。安装器自己 cp 过一次，但这条路径由 agent 独立调用，得自己兜底。"""
    if not settings_path.is_file():
        return
    stem = f"{settings_path.name}.bak.{time.strftime('%Y%m%d%H%M%S')}"
    backup = settings_path.with_name(stem)
    n = 1
    while backup.exists():  # 时间戳只到秒：同一秒内再备份不能覆盖前一份
        backup = settings_path.with_name(f"{stem}-{n}")
        n += 1
    try:
        backup.write_bytes(settings_path.read_bytes())
    except OSError:
        pass  # 备份失败不该拦住主流程；原文件此刻还没被动过


def merge_allow(
    settings_path: Path, entries: list[str], dry_run: bool = False, tag: str = "[permissions_allow]",
    backup: bool = True,
) -> tuple[list[str], list[str]]:
    """把 entries 幂等追加进 permissions.allow，返回 (新增, 已存在)。dry_run 时不写盘。"""
    data = load_settings(settings_path, tag)
    perms = data.setdefault("permissions", {})
    if not isinstance(perms, dict):
        raise SystemExit(f"{tag} settings.json 的 permissions 不是对象，拒绝覆盖")
    allow = perms.setdefault("allow", [])
    if not isinstance(allow, list):
        raise SystemExit(f"{tag} settings.json 的 permissions.allow 不是数组，拒绝覆盖")

    have = set(allow)
    added = [e for e in entries if e not in have]
    existing = [e for e in entries if e in have]
    if dry_run or not added:
        return added, existing

    if backup:
        backup_settings(settings_path)
    perms["allow"] = allow + added
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )  # 不含密钥，保留文件原有权限
    return added, existing


def replace_allow(
    settings_path: Path,
    stale: list[str],
    replacements: list[str],
    dry_run: bool = False,
    tag: str = "[permissions_allow]",
    backup: bool = True,
) -> tuple[list[str], list[str]]:
    """把 allow 里的旧宽规则 ``stale`` 换成更窄的 ``replacements``，返回 (删掉的, 新增的)。

    只在清单里**确实有** stale 条目时动手：没有旧规则说明用户当初没授权过，新增窄规则
    就成了扩权，必须走 ``merge_allow`` 那条先征得同意的路径。replacements 必须是
    stale 的子集权限（由调用方保证），所以这一步对用户来说只会收窄、不会放宽。
    """
    data = load_settings(settings_path, tag)
    perms = data.get("permissions")
    if not isinstance(perms, dict):
        return [], []
    allow = perms.get("allow")
    if not isinstance(allow, list):
        return [], []
    removed = [e for e in allow if e in set(stale)]
    if not removed:
        return [], []
    kept = [e for e in allow if e not in set(stale)]
    added = [e for e in replacements if e not in set(kept)]
    if dry_run:
        return removed, added
    if backup:  # 调用方一次操作里连改多次时，只让第一次备份（备份里才是原始配置）
        backup_settings(settings_path)
    perms["allow"] = kept + added
    settings_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return removed, added


def report(
    settings_path: Path, added: list[str], existing: list[str], dry_run: bool, tag: str
) -> None:
    """把结果讲给人听。措辞是给用户过目的，调用方不要 grep 它来判状态。"""
    print(f"{tag} 免审清单目标：{settings_path} 的 permissions.allow")
    for entry in existing:
        print(f"  = 已在清单中：{entry}")
    for entry in added:
        print(f"  + {'将新增' if dry_run else '已新增'}：{entry}")
    if not added:
        print(f"{tag} 无需改动：应有条目已全部在 permissions.allow 中")
    elif dry_run:
        print(f"{tag} dry-run，未写盘。征得用户同意后去掉 --dry-run 再执行。")
    else:
        print(f"{tag} 已写入 {len(added)} 条（原有条目未改动），重启 Claude Code 会话后生效")
