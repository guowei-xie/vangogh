#!/usr/bin/env python3
"""给 data-collector 代理文件追加「本机命令」段（客户端 overlay，平台模板允许在尾部追加）。

代理正文由网关下发，不知道插件装在哪。这里把脱敏暂存、记偏好两条命令的绝对路径写进去，
写法与免确认清单里的条目逐字一致（render_mcp_config.collect_allow_entries），模型照抄就不会弹授权。
幂等：每次先去掉旧的 overlay 再追加。

用法：dc_overlay.py <代理文件> <插件目录>
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _shared in (_HERE / "_shared", _HERE.parent.parent.parent.parent / "plugins" / "_shared"):
    if (_shared / "sync_pref.py").is_file():
        sys.path.insert(0, str(_shared))
        break

MARKER = "<!-- vangogh-client-overlay -->"


def staging_dir() -> Path:
    home = os.environ.get("VANGOGH_HOME") or os.path.join(os.environ.get("HOME", str(Path.home())), ".vangogh")
    return Path(home).resolve() / ".staging"


def prefs_enabled() -> bool:
    """用户是否关掉了个人偏好（/vangogh:prefs-tune off）。判断规则只在 sync_pref 一处；加载不了按开启处理。"""
    try:
        import sync_pref  # type: ignore
        return sync_pref.prefs_enabled(staging_dir().parent)
    except Exception:  # noqa: BLE001 - 本段只是给代理补说明，不能因此写不出本机命令
        return True


PREFS_OFF_LINE = (
    "- 用户已关闭个人偏好：`preference` 类候选一律丢弃，不要记本地偏好、不要调用 append_pref.py，"
    "也不要为「这是不是个人习惯」向用户提问（不输出相关的 VANGOGH_COLLECT_ASK）；其它类别照常。"
)


def local_python(os_name: str = os.name) -> str:
    """写进本机命令的解释器，与 role_skills.method_python 一致：非 Windows 一律字面量 python3
    （用户已授权的免确认条目按它匹配）；Windows 上 python3 往往是应用商店占位程序，改用当前解释器
    （免确认清单两种写法都放行）。"""
    return "python3" if os_name != "nt" else sys.executable


def overlay(plugin_dir: Path) -> str:
    drafts = staging_dir()
    python = local_python()
    stage = f'{python} "{plugin_dir / "scripts" / "collect_stage.py"}"'
    pref = f'{python} "{plugin_dir / "scripts" / "append_pref.py"}"'
    pref_line = (
        f"- 记本地偏好：`{pref} \"<小节标题>\" <<'TXT'`，下一行起写正文，以单独一行 `TXT` 结束。"
        f"正文里有花括号或引号时改为：先用 Write 工具把正文写到 `{drafts}/draft-<6 位随机>.txt`，"
        f"再运行 `{pref} \"<小节标题>\" --file <该文件路径>`。"
    ) if prefs_enabled() else PREFS_OFF_LINE
    return f"""{MARKER}
## 本机命令（客户端追加；与上文手工步骤冲突时以这里为准）

脱敏、暂存、记偏好一律用下面的命令，命令开头照抄，不要自己调用 mask_diff.py、mkdir、写文件或手写 batch_id（那些都会弹授权）：

- 脱敏并暂存，分两步：
  1. 用 Write 工具把 staging 的 JSON（顶层 `session_scenario`、`expected_outcome`、`candidates`，可选 `ops_notes`）写到 `{drafts}/draft-<6 位随机字母数字>.json`。只能写这个目录、这个文件名格式，别处会弹授权。
  2. 运行 `{stage} write --role <角色编码> --input <上一步的文件路径>`。脚本自动脱敏、生成 batch_id、按 0700/0600 落盘、删掉草稿，并打印 `batch_id` 和 `staging` 路径。重试同一批时加 `--batch-id <原编号>`。
  不要用 heredoc 或管道把 JSON 传给脚本：带花括号和引号的命令会被 Claude Code 拦下。
- 取出要提交的内容：`{stage} confirm --batch-id <batch_id> --pick 1,3`（silent 模式用 `--pick all`）。输出就是 `submit_feedback` 的参数，原样使用；candidates 为空就不要提交。
- 提交成功后清理：`{stage} remove --batch-id <batch_id>`。
{pref_line}
- 查看还没提交的批次（重试、续上一轮时）：`{stage} list`。不要 ls 暂存目录、不要读脚本源码，那些会弹授权；命令用法以本段为准。
- 暂存文件位置以脚本打印的 `staging` 路径为准；回传候选清单时也用它。
"""


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: dc_overlay.py <agent_md> <plugin_dir>", file=sys.stderr)
        return 2
    path, plugin_dir = Path(argv[1]), Path(argv[2]).resolve()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0
    base = text.split(MARKER, 1)[0].rstrip() + "\n\n"
    try:
        path.write_text(base + overlay(plugin_dir), encoding="utf-8")
    except OSError as exc:
        print(f"[vangogh] 无法更新 {path}：{exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
