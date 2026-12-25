"""/vangogh:ask 的前置检查：MCP 通道可用 → 角色变化 → 数据源可达性 → 输出本轮约束。

问题文字与 ``--roles`` 不经过本脚本（避免用户输入里的引号把命令行弄坏），命令正文里
用 $ARGUMENTS 直接交给模型。
"""
from __future__ import annotations

import threading
import time

from _cmdlib import cached_packs, call_tool, fail, force_utf8_io, require_config
from vangogh_probe import run_probe  # type: ignore  # _cmdlib 已把 _shared 加进 sys.path

PROBE_TOTAL_SECONDS = 12  # 可达性探测的总时限：角色多、数据源慢时也不让用户干等


def _cached_packs() -> list[dict]:
    packs = []
    for data in cached_packs():
        desc = str(data.get("description") or data.get("name") or "").strip().splitlines()
        packs.append({"role": data["role"], "version": str(data.get("version") or ""),
                      "description": desc[0] if desc else ""})
    return packs


def main() -> None:
    force_utf8_io()
    gateway, token = require_config()

    # 1) MCP 通道：与 doctor 同一套三步自检（握手 → 工具清单 → 角色列表）
    steps = run_probe(gateway, token)
    bad = next((st for st in steps if not st.ok), None)
    if bad is not None and bad.name != "角色":
        fail(f"vangogh 取数通道不可用：{bad.detail}。\n"
             "       修好之前不要用 curl 等方式直接请求网关取数；把原因和修复办法告诉用户后停止。\n"
             "       修复：按提示处理后完全退出并重新打开 Claude Code；仍不行运行 /vangogh:doctor。")

    packs = _cached_packs()
    if not packs:
        fail("本机还没有角色缓存。请新开一个会话让它自动同步；仍不行运行 /vangogh:doctor。")

    # 2) 角色变化：会话开始后才发生的新增 / 撤销 / 升版（角色列表来自自检第三步）
    remote = None
    if bad is None:
        remote = {r.get("code"): r for r in steps[-1].data if isinstance(r, dict) and r.get("code")}
    local = {p["role"]: p for p in packs}
    notes = []
    if remote is None:
        notes.append(f"角色变化检查失败（{bad.detail}），本轮按本机缓存继续。")
    else:
        granted = sorted(set(remote) - set(local))
        revoked = sorted(set(local) - set(remote))
        if granted:
            notes.append("新授权角色 " + ", ".join(granted) + " 还没缓存到本机，新开会话后可用。")
        if revoked:
            notes.append("角色 " + ", ".join(revoked) + " 已被撤销，本轮不可用。")
            packs = [p for p in packs if p["role"] not in revoked]
        for code, item in sorted(remote.items()):
            lo = local.get(code)
            gw_ver = str(item.get("current_version") or "")
            if lo and gw_ver and gw_ver != lo["version"]:
                notes.append(f"{code} 已发布新版本 {gw_ver}（本机 {lo['version']}），新开会话后生效。")
    if not packs:
        # 角色变化（比如刚授权了新角色）要一并说出来，否则用户只看到「没有角色」不知道下一步。
        extra = ("\n       " + "\n       ".join(notes)) if notes else ""
        fail("当前没有可用角色（可能都已被撤销）。请运行 /vangogh:role-status 查看。" + extra)

    # 3) 数据源可达性：并发探测（同时最多 3 个），设总时限。
    #    用守护线程而不是 ThreadPoolExecutor：线程池退出时（以及解释器退出时）要等所有
    #    任务跑完，总时限就形同虚设；守护线程到点直接丢下，不拖住命令。
    snaps: dict[str, object] = {}
    gate = threading.Semaphore(3)
    started = time.monotonic()
    deadline = started + PROBE_TOTAL_SECONDS

    def probe(role: str) -> None:
        with gate:
            if time.monotonic() >= deadline:
                return
            # 单个请求只给「剩余时间」：否则它和总时限同时到期，慢请求会被报成连不上网关。
            remaining = max(0.5, deadline - time.monotonic())
            snaps[role] = call_tool(gateway, token, "check_role_reachability", {"role_code": role}, remaining)

    threads = [threading.Thread(target=probe, args=(p["role"],), daemon=True) for p in packs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    snaps = dict(snaps)  # 到点后仍在跑的线程可能还会写入，先拍个快照
    elapsed = time.monotonic() - started

    print("=== vangogh ask ===")
    print("状态: READY")
    if notes:
        print("\n--- 角色变化 ---")
        for n in notes:
            print("- " + n)
    print("\n可用角色:")
    for p in packs:
        print(f"- {p['role']} (v{p['version']})" + (f" - {p['description']}" if p["description"] else ""))
    print("\n--- 数据源可达性 ---")
    any_bad = False
    for p in packs:
        snap = snaps.get(p["role"])
        if snap is None or getattr(snap, "timed_out", False):
            print(f"- {p['role']}: 探测超时（>{PROBE_TOTAL_SECONDS}s），数据源状态未知")
            continue
        if not snap.ok or not isinstance(snap.body, dict):
            print(f"- {p['role']}: 探测失败（{snap.hint()}），数据源状态未知")
            continue
        ok = snap.body.get("tables_ok") or []
        bad = snap.body.get("tables_unreachable") or []
        print(f"- {p['role']}: 可达 {len(ok)} 张 / 不可达 {len(bad)} 张")
        for entry in bad:
            any_bad = True
            print(f"    ✗ {entry.get('table')} [{entry.get('code', '?')}]")
    if any_bad:
        print("如果用户的问题依赖 ✗ 表，先告诉用户数据源故障，不要硬写 SQL 绕过。")
    print(f"（检查耗时 {elapsed:.1f}s）")


if __name__ == "__main__":
    main()
