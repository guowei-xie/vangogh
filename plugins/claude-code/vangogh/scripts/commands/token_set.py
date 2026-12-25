"""/vangogh:token-set <token>：写入 ~/.vangogh/token（600），并验证一次。

MCP 连接时由 headersHelper（scripts/mcp_headers.sh）现读这个文件，所以写完就生效，
不用再改任何配置、也不用重启。
"""
from __future__ import annotations

import os
import re
import sys

from _cmdlib import call_tool, force_utf8_io, vangogh_home
from vangogh_config import resolve_gateway_url  # type: ignore

# 网关签发的 token 是 urlsafe base64；mcp_headers.sh 用同一字符集校验
TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]+\Z")


def main(argv: list[str]) -> None:
    force_utf8_io()
    if len(argv) > 1:
        print("[FAIL] token 中间不应有空格，请从管理员发来的内容中原样复制后重试。")
        return
    token = "".join(argv).strip()
    if not token:
        print("用法：/vangogh:token-set <token>。token 请向管理员申请。")
        return
    if not TOKEN_RE.match(token):
        print("[FAIL] token 格式不对（只应包含字母、数字和 . _ -），请从管理员发来的内容中原样复制后重试。")
        return
    # 先验证再落盘：token 确认无效时不覆盖原来能用的那个。
    gateway = resolve_gateway_url()
    verified = ""
    if gateway:
        res = call_tool(gateway, token, "list_role_packs", {})
        if res.ok and isinstance(res.body, list):
            verified = f"验证通过：可用角色 {len(res.body)} 个。"
        elif res.kind == "auth":
            kept = "原有 token 保持不变" if (vangogh_home() / "token").is_file() else "本机仍然没有 token"
            print(f"[FAIL] 验证未通过：{res.hint()}\n没有写入，{kept}。")
            return
        else:
            verified = f"[WARN] 暂时没能验证这个 token（{res.hint()}），已先写入；稍后可运行 /vangogh:doctor 确认。"
    home = vangogh_home()
    home.mkdir(parents=True, exist_ok=True)
    path = home / "token"
    tmp = path.with_name("token.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token)
    os.replace(tmp, path)
    print("token 已写入 ~/.vangogh/token（仅本机可读）。")

    if verified:
        print(verified)
    print("MCP 连接会在下一次请求时自动换用新 token，不用重启。")


if __name__ == "__main__":
    main(sys.argv[1:])
