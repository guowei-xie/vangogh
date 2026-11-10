#!/usr/bin/env python3
"""个人偏好的远端同步：拉/推/开关。

设计原则：
- 本地 ``~/.vangogh/preferences.md`` 是真理副本，所有同步动作都不阻塞本地写。
- 状态全部落在 ``~/.vangogh/preferences.meta.json``：
    {
      "version": 12,           # server-issued 单调版本
      "hash": "<sha256>",
      "last_pull_at": "...",
      "last_push_at": "...",
      "sync_enabled": true,
      "dirty": false,          # 本地有未推上去的修改
      "last_conflict_at": "...",
      "last_conflict_remote_path": "/.../preferences.remote-<ts>.md"
    }

子命令：
  pull            -- 拉一次远端；server 更新则备份本地后覆盖
  push            -- 把本地推到远端；冲突时写 remote-<ts>.md 并提示
  status          -- 打印 meta + 本地哈希 + 同步状态
  set-sync on|off -- 切开关（同步动作仍走 set_preference_sync）

环境变量：
  VANGOGH_HOME            本地状态根（默认 ~/.vangogh）
  VANGOGH_GATEWAY_URL     网关 URL
  VANGOGH_SOURCE_CLIENT   埋点字段：claude/codex/openclaw/admin/unknown
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Windows 兼容层（与本模块同目录）
try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

DEFAULT_SOURCE_CLIENT = "unknown"
USER_AGENT = "vangogh-sync-pref/0.1.0"
PREF_MAX_BYTES = 20 * 1024  # 与服务端一致


def _now_iso() -> str:
    # plugin 脚本走系统 python3，可能 <3.11；保留 timezone.utc 写法。
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")  # noqa: UP017


def _vangogh_home() -> Path:
    home = os.environ.get("VANGOGH_HOME") or os.path.join(
        os.environ.get("HOME", str(Path.home())), ".vangogh"
    )
    return Path(home)


def _paths() -> dict[str, Path]:
    home = _vangogh_home()
    return {
        "home": home,
        "pref": home / "preferences.md",
        "meta": home / "preferences.meta.json",
        "token": home / "token",
    }


def _source_client() -> str:
    return os.environ.get("VANGOGH_SOURCE_CLIENT", DEFAULT_SOURCE_CLIENT) or DEFAULT_SOURCE_CLIENT


def _read_meta(meta_path: Path) -> dict[str, Any]:
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "version": 0,
            "hash": "",
            "sync_enabled": True,
            "dirty": False,
        }


def _write_meta(meta_path: Path, meta: dict[str, Any]) -> None:
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = meta_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, meta_path)


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_pref(pref_path: Path) -> str:
    try:
        return pref_path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _atomic_write_pref(pref_path: Path, content: str) -> None:
    pref_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = pref_path.with_suffix(".md.tmp")
    tmp.write_text(content, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, pref_path)


def _read_token() -> str | None:
    token_path = _paths()["token"]
    try:
        return token_path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _call(tool: str, body: dict[str, Any], timeout: float = 10.0) -> tuple[int, dict[str, Any]]:
    gateway = os.environ.get("VANGOGH_GATEWAY_URL", "").rstrip("/")
    token = _read_token()
    if not gateway or not token:
        return 0, {"error": {"code": "NO_GATEWAY_OR_TOKEN"}}
    url = f"{gateway}/mcp/v1/{tool}"
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8") or "{}")
            return resp.status, payload
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            payload = {"error": {"code": "HTTP_ERROR", "message": str(exc)}}
        return exc.code, payload
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, {"error": {"code": "NETWORK_ERROR", "message": str(exc)}}


def cmd_pull(_args: argparse.Namespace) -> int:
    p = _paths()
    meta = _read_meta(p["meta"])
    if not meta.get("sync_enabled", True):
        print("[sync-pref] sync_enabled=false，跳过 pull", file=sys.stderr)
        return 0

    status, resp = _call("get_preference", {"local_version": int(meta.get("version", 0) or 0)})
    if status == 0:
        # 网络/配置缺失：静默成功，本地不动；不更新 last_pull_at
        print(f"[sync-pref] pull 跳过：{resp.get('error', {}).get('code')}", file=sys.stderr)
        return 0
    if status >= 400:
        print(
            f"[sync-pref] pull 失败 HTTP {status} code={resp.get('error', {}).get('code')}",
            file=sys.stderr,
        )
        return 0  # 不阻塞客户端使用

    server_status = resp.get("status")
    meta["last_pull_at"] = _now_iso()
    if server_status == "not_modified":
        _write_meta(p["meta"], meta)
        print(f"[sync-pref] pull: not_modified (version={meta.get('version')})")
        return 0

    server_version = int(resp.get("version", 0) or 0)
    server_content = resp.get("content", "") or ""
    server_hash = resp.get("hash", "") or _sha256_hex(server_content)
    meta["sync_enabled"] = bool(resp.get("sync_enabled", True))

    if server_status == "empty" and server_version == 0:
        # 服务端从未写过：保留本地，把 dirty 置 true，等下次 push
        local_content = _read_pref(p["pref"])
        meta["version"] = 0
        meta["hash"] = ""
        if local_content:
            meta["dirty"] = True
        _write_meta(p["meta"], meta)
        print("[sync-pref] pull: server 端尚无偏好，保留本地，待下次 push")
        return 0

    # server 端有内容
    local_content = _read_pref(p["pref"])
    local_hash = _sha256_hex(local_content) if local_content else ""

    if local_hash and local_hash != meta.get("hash") and local_hash != server_hash:
        # 本地有未推送的修改，server 端也变了 → 留下 remote 备份，不覆盖本地
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        remote_path = p["home"] / f"preferences.remote-{ts}.md"
        remote_path.write_text(server_content, encoding="utf-8")
        meta["dirty"] = True
        meta["last_conflict_at"] = _now_iso()
        meta["last_conflict_remote_path"] = str(remote_path)
        _write_meta(p["meta"], meta)
        print(
            f"[sync-pref] 冲突：本地与远端各自有改动；server 版已存到 {remote_path}，"
            "请运行 /vangogh:prefs-resolve",
            file=sys.stderr,
        )
        return 2

    # 否则可以安全覆盖：本地与 meta.hash 一致（无本地未推改动）
    if local_hash and local_hash != server_hash:
        backup = p["home"] / f"preferences.local-{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
        try:
            shutil.copy2(p["pref"], backup)
        except OSError:
            pass
    _atomic_write_pref(p["pref"], server_content)
    meta["version"] = server_version
    meta["hash"] = server_hash
    meta["dirty"] = False
    _write_meta(p["meta"], meta)
    print(f"[sync-pref] pull: 已更新到 version={server_version}")
    return 0


def cmd_push(_args: argparse.Namespace) -> int:
    p = _paths()
    meta = _read_meta(p["meta"])
    if not meta.get("sync_enabled", True):
        print("[sync-pref] sync_enabled=false，跳过 push", file=sys.stderr)
        return 0

    content = _read_pref(p["pref"])
    if not content:
        print("[sync-pref] 本地无偏好，无需 push", file=sys.stderr)
        return 0

    if len(content.encode("utf-8")) > PREF_MAX_BYTES:
        print(
            f"[sync-pref] 本地超过 {PREF_MAX_BYTES} 字节软上限，请整理后再 push",
            file=sys.stderr,
        )
        return 3

    local_hash = _sha256_hex(content)
    if local_hash == meta.get("hash") and not meta.get("dirty"):
        # 与已同步状态一致，不需要 push
        return 0

    status, resp = _call(
        "put_preference",
        {
            "content": content,
            "base_version": int(meta.get("version", 0) or 0),
            "source_client": _source_client(),
        },
    )
    if status == 0:
        meta["dirty"] = True
        _write_meta(p["meta"], meta)
        print(f"[sync-pref] push 跳过：{resp.get('error', {}).get('code')}", file=sys.stderr)
        return 0

    if status == 422 and resp.get("error", {}).get("code") == "PREF_CONFLICT":
        details = resp["error"].get("details", {}) or {}
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        remote_path = p["home"] / f"preferences.remote-{ts}.md"
        remote_path.write_text(details.get("server_content", "") or "", encoding="utf-8")
        meta["dirty"] = True
        meta["last_conflict_at"] = _now_iso()
        meta["last_conflict_remote_path"] = str(remote_path)
        _write_meta(p["meta"], meta)
        print(
            f"[sync-pref] PREF_CONFLICT：server.version={details.get('server_version')}，"
            f"已写 {remote_path}，请运行 /vangogh:prefs-resolve",
            file=sys.stderr,
        )
        return 2

    if status >= 400:
        meta["dirty"] = True
        _write_meta(p["meta"], meta)
        print(
            f"[sync-pref] push 失败 HTTP {status} code={resp.get('error', {}).get('code')}",
            file=sys.stderr,
        )
        return 0

    server_version = int(resp.get("version", 0) or 0)
    meta["version"] = server_version
    meta["hash"] = local_hash
    meta["dirty"] = False
    meta["last_push_at"] = _now_iso()
    _write_meta(p["meta"], meta)
    print(f"[sync-pref] push: ok (version={server_version})")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    p = _paths()
    meta = _read_meta(p["meta"])
    content = _read_pref(p["pref"])
    local_hash = _sha256_hex(content) if content else ""
    meta_out = dict(meta)
    meta_out["local_bytes"] = len(content.encode("utf-8"))
    meta_out["local_hash"] = local_hash
    meta_out["in_sync"] = bool(meta.get("hash") and meta["hash"] == local_hash and not meta.get("dirty"))
    print(json.dumps(meta_out, ensure_ascii=False, indent=2))
    return 0


def cmd_set_sync(args: argparse.Namespace) -> int:
    enabled = args.value == "on"
    p = _paths()
    status, resp = _call(
        "set_preference_sync",
        {"enabled": enabled, "source_client": _source_client()},
    )
    meta = _read_meta(p["meta"])
    meta["sync_enabled"] = enabled
    _write_meta(p["meta"], meta)
    if status == 0:
        print(f"[sync-pref] sync_enabled={enabled}（本地已切换；网关不可达，待下次同步生效）")
    elif status >= 400:
        print(
            f"[sync-pref] sync_enabled={enabled}（本地已切换；服务端返回 HTTP {status}）",
            file=sys.stderr,
        )
    else:
        print(f"[sync-pref] sync_enabled={enabled}（已与服务端同步）")
    if enabled and status not in (0,):
        return cmd_pull(args)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sync_pref")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pull").set_defaults(func=cmd_pull)
    sub.add_parser("push").set_defaults(func=cmd_push)
    sub.add_parser("status").set_defaults(func=cmd_status)
    set_sync = sub.add_parser("set-sync")
    set_sync.add_argument("value", choices=("on", "off"))
    set_sync.set_defaults(func=cmd_set_sync)
    return parser


def main(argv: list[str]) -> int:
    force_utf8_io()
    parser = _build_parser()
    args = parser.parse_args(argv[1:])
    # 全局互斥锁：避免 bootstrap + append_pref 并发 push 把 meta 写乱
    p = _paths()
    p["home"].mkdir(parents=True, exist_ok=True)
    lock_path = p["home"] / ".sync_pref.lock"
    with open(lock_path, "w") as lock_fp:
        try:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
        except OSError:
            pass
        try:
            return int(args.func(args) or 0)
        finally:
            try:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main(sys.argv))
