#!/usr/bin/env python3
"""Render a Codex-adapted data-collector agent file from the shared cache."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

# Windows 兼容层（UTF-8 I/O + BOM 容忍）
_HERE = __import__("pathlib").Path(__file__).resolve().parent
for _shared in (
    _HERE / "_shared",
    _HERE.parent.parent.parent.parent / "plugins" / "_shared",
):
    if (_shared / "windows_compat.py").is_file():
        __import__("sys").path.insert(0, str(_shared))
        break
try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

CODEX_OVERLAY = """\

---

## Codex-only interaction overlay

以上主体内容来自共享 data-collector SystemAgent，可能包含 Claude Code 的
`AskUserQuestion` 交互描述。当前运行环境是 Codex，执行时必须按本节覆盖：

1. 不调用、不引用 Claude Code 的 `AskUserQuestion`。
2. 生成 candidates、脱敏、写 staging 文件、提交 `submit_feedback`、写入
   `preferences.md` 的数据契约不变。
   - staging 目录固定为 `~/.vangogh/.staging`，目录权限必须为 `700`，
     staging 文件权限必须为 `600`。
   - `submit_feedback` payload 必须包含顶层 `role_code`、`batch_id`、
     `source_session_hash`、`session_scenario`、`expected_outcome`、`candidates`。
   - `session_scenario`（≤ 2000 字符）必须解释本轮会话**为什么**会产出这些反馈
     （目标 / 问题 / 关联）；`expected_outcome`（≤ 1000 字符）必须包含**可验证**
     的验收条件（如「同表 run_query 200」「同 batch 用例一次返回」），不能只写愿景。
   - 非 preference candidate 可以是轻量候选；最小字段为
     `id/category/summary/diff_or_new`。
   - `target_kind` 可省略，默认等于 `category`；如果提供，必须与
     `category` 一致。
   - `target_code` 与 `asset_payload` 可省略，后台会在素材/提案阶段再结构化。
   - 如果提供 `asset_payload`，必须符合对应资产契约，例如：
     `sql_template` 至少包含 `code/name/sql/params_schema/owner`，
     `method` 至少包含 `code/name/description`。
3. 征询用户确认时优先使用 Codex 的 `request_user_input` 工具：
   - 每条 candidate 对应一个问题，`id` 使用候选 id 的小写形式（如 `c1`）。
   - `header` 使用候选 id（如 `C1`）。
   - `question` 简要包含 summary、目标动作、risk（若有）。
   - 每个问题只提供两个互斥选项。
   - 默认选项必须放第一项并命名为 `跳过 (Recommended)`。
   - 非 preference 类候选的确认选项命名为 `上报反馈池`。
   - preference 类候选的确认选项命名为 `写入本地偏好`。
   - `request_user_input` 单次最多发送 3 个问题；候选超过 3 条时分批询问。
4. 仅当用户选择确认选项后，才把对应 candidate 标记为 `user_confirmed=true`。
5. 若当前 Codex 环境没有 `request_user_input` 工具，则退化为普通文本确认：
   - 展示候选列表和 staging 文件路径。
   - 明确说明默认全部跳过。
   - 只有当用户明确回复候选 id（例如 `C1,C3`）时才行动。
   - 用户未明确选择、回复空、回复跳过或取消时，不调用 `submit_feedback`，
     不写 `preferences.md`。
6. 调用反馈池时必须使用本插件受控 helper，不要手写 `urllib` 或其它 HTTP：
   `python3 <plugin_dir>/scripts/gateway_tool.py submit_feedback --role-code <role_code> --staging-path <staging_json> --confirm-ids C1,C2 --payload-json '{}'`。
   helper 会统一补齐鉴权、错误处理、幂等和脱敏 marker 隔离；提交成功后立即删除 staging；
   失败时保留 staging 文件，便于重试。
"""


def render(source: Path, destination: Path) -> None:
    content = source.read_text(encoding="utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content.rstrip() + CODEX_OVERLAY + "\n", encoding="utf-8")
    try:
        os.chmod(destination, 0o600)
    except OSError:
        pass


def main() -> int:
    force_utf8_io()
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("destination")
    args = parser.parse_args()

    source = Path(args.source).expanduser()
    destination = Path(args.destination).expanduser()
    if not source.is_file():
        parser.error(f"source not found: {source}")
    render(source, destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
