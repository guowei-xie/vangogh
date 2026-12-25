"""连接三步自检：握手 → 取工具清单并核对 → 调一次 list_role_packs。

只测握手证明不了什么：网关对任意协议版本都会回显成功，坏掉时也报正常。三步都过，才说明
「token 有效、MCP 通道可用、模型拿得到取数工具、角色可见」。doctor 与 /ask 共用。

命令行：python3 vangogh_probe.py  → 打印每一步结果，全部通过退出 0，否则 1。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from vangogh_config import read_token, resolve_gateway_url  # noqa: E402
from vangogh_http import GatewayResult, call_tool, rpc  # noqa: E402

PROTOCOL_VERSION = "2025-06-18"
REQUIRED_TOOLS = ("list_tables", "describe_table", "run_query")


class ProbeStep:
    def __init__(self, name: str, ok: bool, detail: str, data: object = None) -> None:
        # data：这一步拿到的结果（目前只有「角色」一步带 list_role_packs 的返回，/ask 拿来比对角色变化）
        self.name, self.ok, self.detail, self.data = name, ok, detail, data


def _fail(name: str, res: GatewayResult, what: str) -> ProbeStep:
    return ProbeStep(name, False, f"{what}：{res.hint()}")


def run_probe(gateway: str = "", token: str = "", timeout: float = 10.0) -> list[ProbeStep]:
    gateway = gateway or resolve_gateway_url()
    token = token or read_token()
    if not gateway or not token:
        return [ProbeStep("配置", False, "缺少 token 或网关地址：请运行 /vangogh:token-set <token>")]
    steps: list[ProbeStep] = []

    res = rpc(gateway, token, "initialize", {
        "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
        "clientInfo": {"name": "vangogh-probe", "version": "1"},
    }, rid=1, timeout=timeout)
    result = res.body.get("result") if res.ok and isinstance(res.body, dict) else None
    if not isinstance(result, dict) or (result.get("serverInfo") or {}).get("name") != "vangogh":
        steps.append(_fail("握手", res, "MCP 握手失败") if not res.ok
                     else ProbeStep("握手", False, "网关没有返回 vangogh 的握手信息（地址可能指错了服务）"))
        return steps
    steps.append(ProbeStep("握手", True, f"协议版本 {result.get('protocolVersion', '?')}"))

    res = rpc(gateway, token, "tools/list", {}, rid=2, timeout=timeout)
    tools = []
    if res.ok and isinstance(res.body, dict):
        tools = [t.get("name") for t in (res.body.get("result") or {}).get("tools", []) if isinstance(t, dict)]
    if not res.ok:
        steps.append(_fail("工具清单", res, "取工具清单失败"))
        return steps
    missing = [t for t in REQUIRED_TOOLS if t not in tools]
    if missing:
        steps.append(ProbeStep("工具清单", False, f"工具清单缺少 {', '.join(missing)}"))
        return steps
    steps.append(ProbeStep("工具清单", True, f"{len(tools)} 个工具"))

    res = call_tool(gateway, token, "list_role_packs", {}, timeout=timeout)
    if not res.ok or not isinstance(res.body, list):
        steps.append(_fail("角色", res, "读取角色列表失败") if not res.ok
                     else ProbeStep("角色", False, "角色列表格式不对"))
        return steps
    steps.append(ProbeStep("角色", True, f"可用角色 {len(res.body)} 个", res.body))
    return steps


def main() -> int:
    steps = run_probe()
    for s in steps:
        print(f"  [{'OK' if s.ok else 'FAIL'}] {s.name}：{s.detail}")
    return 0 if steps and all(s.ok for s in steps) else 1


if __name__ == "__main__":
    sys.exit(main())
