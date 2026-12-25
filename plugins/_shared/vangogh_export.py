#!/usr/bin/env python3
"""把一条只读 SQL 的全量明细导出成本地 CSV（两套客户端共用）。

为什么要有它：模型通道（MCP）的结果整个进模型上下文，网关给它设了行数和大小上限；
用户确实要几万行明细时，分页拉进对话既塞不下也容易算错。这里走网关的脚本通道
（REST ``POST <网关>/mcp/v1/run_query``，同一套鉴权、权限、脱敏与审计，只是不套模型
上下文的上限，最多到网关的 row_limit），结果直接写成文件，只把摘要打印给模型。

用法（SQL 从文件读，``-`` 表示 stdin，避免命令行引号把 SQL 弄坏）::

    python3 vangogh_export.py --role <角色编码> --sql-file q.sql --name 秋季明细

退出码：0 成功；2 参数或本机配置问题；3 token 无效；4 被限流；5 SQL 或网关报错；6 网络不通。
token 只从本机文件读取，任何输出里都不会出现。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vangogh_config import read_token, resolve_gateway_url  # type: ignore  # noqa: E402
from vangogh_http import post_json  # type: ignore  # noqa: E402
from vangogh_version import user_agent  # type: ignore  # noqa: E402

EXIT_CODES = {"config": 2, "auth": 3, "rate_limited": 4, "http": 5, "network": 6}
TIMEOUT_S = 120.0  # 网关查询最长约 40 秒，10 万行的传输再留余量
PREVIEW_ROWS = 5
DEFAULT_DIR = "vangogh-exports"
_NAME_BAD = re.compile(r"[^\w\-]+", re.UNICODE)


def safe_name(name: str) -> str:
    cleaned = _NAME_BAD.sub("_", name or "").strip("_")[:40]
    return cleaned or "export"


def prepare_dir(out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    ignore = out_dir / ".gitignore"
    if out_dir.name == DEFAULT_DIR and not ignore.exists():
        # 明细是业务数据，别被顺手 git add 进仓库
        ignore.write_text("*\n", encoding="utf-8")
    return out_dir


def write_csv(path: Path, columns: list[str], rows: list[list[Any]]) -> None:
    tmp = path.with_name(path.name + ".part")
    # utf-8-sig：Excel 直接双击打开不乱码
    with tmp.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if v is None else v for v in row])
    os.replace(tmp, path)


def _error_text(res: Any) -> str:
    body = res.body if isinstance(res.body, dict) else {}
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    parts = [str(err.get(k)) for k in ("code", "message", "hint") if err.get(k)]
    return "；".join(parts) or res.hint() or res.detail or f"HTTP {res.status}"


def run(gateway: str, token: str, role: str, sql: str, out_dir: Path, name: str,
        channel: str = "claude-export", timeout: float = TIMEOUT_S) -> int:
    if not gateway or not token:
        print("状态: FAIL\n原因: 缺少网关地址或 token，先运行客户端自检（doctor）。", file=sys.stderr)
        return EXIT_CODES["config"]
    if not sql.strip():
        print("状态: FAIL\n原因: SQL 为空。", file=sys.stderr)
        return EXIT_CODES["config"]
    url = f"{gateway.rstrip('/')}/mcp/v1/run_query"
    res = post_json(url, token, {"role_code": role, "sql": sql}, timeout=timeout,
                    user_agent=user_agent(channel))
    if not res.ok:
        print(f"状态: FAIL\n原因: {_error_text(res)}", file=sys.stderr)
        return EXIT_CODES.get(res.kind, 5)
    body = res.body if isinstance(res.body, dict) else {}
    columns = [str(c) for c in body.get("columns") or []]
    rows = body.get("rows") or []
    path = prepare_dir(out_dir) / f"{time.strftime('%Y%m%d-%H%M%S')}-{safe_name(name)}.csv"
    write_csv(path, columns, rows)

    print("=== vangogh 导出 ===")
    print("状态: OK")
    print(f"文件: {path.resolve()}")
    print(f"行数: {len(rows)}")
    print("列: " + ", ".join(columns))
    limit = body.get("effective_limit")
    # 网关在「返回行数等于 LIMIT」时一律标 truncated。LIMIT 是用户自己写的（不是平台补的、
    # 也没被平台压低）时，文件就是用户要的那么多行，不能说成「文件不全」。
    platform_cut = body.get("auto_limit_applied") or body.get("auto_limit_truncated") \
        or body.get("truncate_reason") == "size_limit"
    if body.get("truncated") and not platform_cut:
        print(f"完整: 是（按 SQL 里写的 LIMIT {limit} 导出；表里可能还有更多行，要更多就调大 LIMIT）")
    elif body.get("truncated"):
        print(f"注意: 结果达到上限 {body.get('effective_limit')} 行，后面还有数据，文件不是全量。"
              "请按日期等条件拆成几次分别导出。")
    else:
        print("完整: 是（没有被截断）")
    if rows:
        print(f"前 {min(PREVIEW_ROWS, len(rows))} 行预览:")
        for row in rows[:PREVIEW_ROWS]:
            print("  " + json.dumps(row, ensure_ascii=False, default=str))
    print("说明: 全量数据只在文件里；需要分析时用 Python 读这个 CSV，不要把全部内容读进对话。")
    return 0


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="把只读 SQL 的明细导出成本地 CSV（走网关脚本通道）")
    p.add_argument("--role", required=True, help="角色编码，逐字使用 list_role_packs 返回的值")
    p.add_argument("--sql-file", required=True, help="SQL 文件路径；- 表示从 stdin 读")
    p.add_argument("--name", default="export", help="文件名里的说明，如「秋季明细」")
    p.add_argument("--out-dir", default="", help=f"输出目录，缺省为当前目录下的 {DEFAULT_DIR}/")
    p.add_argument("--gateway-url", default="", help="网关地址，缺省读本机配置")
    return p.parse_args(argv)


def read_sql(spec: str) -> str:
    if spec == "-":
        return sys.stdin.read()
    return Path(spec).expanduser().read_text(encoding="utf-8-sig")


def main(argv: list[str] | None = None, *, gateway: str = "", token: str = "",
         channel: str = "claude-export") -> int:
    args = parse_args(argv)
    try:
        sql = read_sql(args.sql_file)
    except OSError as exc:
        print(f"状态: FAIL\n原因: 读不到 SQL 文件（{type(exc).__name__}）", file=sys.stderr)
        return EXIT_CODES["config"]
    out_dir = Path(args.out_dir).expanduser() if args.out_dir else Path.cwd() / DEFAULT_DIR
    return run(
        gateway or resolve_gateway_url(args.gateway_url),
        token or read_token(),
        args.role, sql, out_dir, args.name, channel=channel,
    )


if __name__ == "__main__":
    try:
        from windows_compat import force_utf8_io  # type: ignore

        force_utf8_io()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
