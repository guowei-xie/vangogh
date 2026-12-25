"""/vangogh:collect：反馈采集的前置检查。"""
from __future__ import annotations

from _cmdlib import PLUGIN_ROOT, fail, force_utf8_io, require_config, vangogh_home


def main() -> None:
    force_utf8_io()
    require_config()
    agent = PLUGIN_ROOT / "agents" / "data-collector.md"
    if (vangogh_home() / "cache" / "data-collector.disabled").exists():
        fail("运营已暂停反馈采集，暂时不能提交反馈。")
    if not agent.is_file():
        fail("反馈采集代理还没下发到本机。请新开一个会话让它自动同步；仍不行就运行 /vangogh:doctor。")
    print("=== vangogh collect ===")
    print("状态: READY")
    print(f"data-collector: {agent}")


if __name__ == "__main__":
    main()
