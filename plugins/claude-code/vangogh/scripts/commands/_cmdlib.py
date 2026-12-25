"""commands/*.py 的公共部分：定位 _shared、读配置、统一的失败输出。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _cand in (os.environ.get("VANGOGH_SHARED_DIR", ""), _HERE.parent / "_shared", _HERE.parents[3] / "_shared"):
    if _cand and (Path(_cand) / "vangogh_config.py").is_file():
        sys.path.insert(0, str(_cand))
        break

from vangogh_config import (  # type: ignore  # noqa: E402
    read_token,
    resolve_gateway_url,
    vangogh_home,
)
from vangogh_http import call_tool, rpc  # type: ignore  # noqa: E402,F401

try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

PLUGIN_ROOT = Path(os.environ.get("VANGOGH_PLUGIN_ROOT") or _HERE.parents[1])


def cached_packs() -> list[dict]:
    """本机缓存的角色包；定义统一在 scripts/list_cached_roles.py。"""
    if str(_HERE.parent) not in sys.path:
        sys.path.insert(0, str(_HERE.parent))
    from list_cached_roles import iter_cached_packs  # type: ignore

    return iter_cached_packs(str(vangogh_home() / "cache"))


def fail(msg: str) -> None:
    print(f"[FAIL] {msg}")
    sys.exit(0)


def require_config() -> tuple[str, str]:
    """返回 (gateway, token)；缺任一项就打印对症提示并退出。"""
    token = read_token()
    if not token:
        fail("token 未配置。请先运行 /vangogh:token-set <token>。")
    gateway = resolve_gateway_url()
    if not gateway:
        fail("找不到网关地址（环境变量与 ~/.vangogh/env 里都没有）。请按 INSTALL.md 重新安装，或运行 /vangogh:doctor。")
    return gateway, token


__all__ = ["PLUGIN_ROOT", "call_tool", "fail", "force_utf8_io", "vangogh_home", "require_config", "rpc"]
