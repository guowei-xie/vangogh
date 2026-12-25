"""/vangogh:role-status：网关侧可用角色 vs 本地缓存版本。"""
from __future__ import annotations

from _cmdlib import cached_packs, call_tool, force_utf8_io, require_config


def main() -> None:
    force_utf8_io()
    gateway, token = require_config()
    cached = {d["role"]: str(d.get("version") or "") for d in cached_packs()}

    res = call_tool(gateway, token, "list_role_packs", {})
    print("=== vangogh 角色状态 ===")
    if not res.ok or not isinstance(res.body, list):
        print(f"网关侧：读取失败，{res.hint()}")
        remote, gateway_known = {}, False
    else:
        gateway_known = True
        remote = {r.get("code"): r for r in res.body if isinstance(r, dict) and r.get("code")}
    for code in sorted(set(remote) | set(cached)):
        r = remote.get(code) or {}
        gw_ver = str(r.get("current_version") or "")
        lo_ver = cached.get(code, "")
        if not gateway_known:
            state = "网关状态未知（读取失败，无法判断是否最新）"
        elif code not in remote and remote:
            state = "已不在授权范围，下次新开会话会清理"
        elif not lo_ver:
            state = "未缓存，下次新开会话会拉取"
        elif gw_ver and gw_ver != lo_ver:
            state = f"有新版本 {gw_ver}，下次新开会话会更新"
        else:
            state = "已是最新"
        name = r.get("name") or ""
        print(f"- {code}{'（' + name + '）' if name else ''}：本地 {lo_ver or '无'}；{state}")
    if not remote and not cached:
        print("（无可用角色）")


if __name__ == "__main__":
    main()
