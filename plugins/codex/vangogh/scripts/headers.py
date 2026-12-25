"""Windows 版 MCP 鉴权头 helper（与 headers.sh 同一契约）。Codex 自己调用，不要把它的输出贴进对话或日志。

Codex 在 Windows 上用 `cmd /C` 执行 http_headers_helper，并且只放行一小份环境变量（没有 HOME、
也没有 VANGOGH_HOME），所以 VANGOGH_HOME 由安装器用 --home 写死在命令里。安装器以 `python -I` 调用：
隔离模式下脚本目录不进 sys.path，本文件只用标准库、不引用同目录模块。
"""

import json
import re
import sys
from pathlib import Path

TOKEN = re.compile(r"[A-Za-z0-9_-]+\Z")
VERSION = re.compile(r"[A-Za-z0-9.+-]+\Z")


def fail(message):
    sys.stderr.write(message + "\n")
    return 1


def main(argv):
    if len(argv) != 3 or argv[0] != "--home":
        return fail("用法：headers.py --home <VANGOGH_HOME> <网关地址>")
    home, gateway = Path(argv[1]), argv[2]
    try:
        configured = (home / "codex" / "gateway").read_text(encoding="utf-8").strip()
        token = (home / "token").read_text(encoding="utf-8-sig").strip()
    except OSError:
        return fail("vangogh MCP 尚未配置，请运行安装器和 token-set。")
    if gateway != configured:
        return fail("vangogh MCP 网关配置已变化，请重新运行安装器。")
    if not TOKEN.fullmatch(token):
        return fail("vangogh token 格式不正确，请运行 token-set。")
    try:
        manifest = Path(__file__).resolve().parents[1] / ".codex-plugin" / "plugin.json"
        version = str(json.loads(manifest.read_text(encoding="utf-8")).get("version") or "")
    except (OSError, ValueError, AttributeError):
        version = ""
    if not VERSION.fullmatch(version):
        version = "unknown"
    # 只含 ASCII：Codex 按 UTF-8 读取，控制台代码页不影响
    sys.stdout.write(json.dumps({
        "Authorization": f"Bearer {token}",
        "X-Vangogh-Client": f"vangogh-codex/{version}",
    }) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
