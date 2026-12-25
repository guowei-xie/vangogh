#!/usr/bin/env python3
"""个人偏好的远端同步：拉 / 推 / 比对 / 解决分歧 / 开关。

判定规则（两套客户端共用这一份）：

- 一边为空（含「只有默认模板」）→ 直接用另一边，不算分歧；
- 两边内容相同 → 已同步；
- 只有一边在上次同步后改过 → 用改过的那边（覆盖前留 1 份备份）；
- 两边都改过且不同 → **分歧**：服务端内容存到 ``preferences.remote.md``，meta 记下
  ``last_conflict_remote_path``，退出码 2。会话启动钩子据此提示模型：先 ``diff`` 看差异，
  互补的合并后 ``resolve merged``，矛盾的列给用户选（``resolve local|remote|merged``）。

偏好上限 ``PREF_MAX_CHARS`` 字（与服务端一致），超出时拒绝推送并提示精简。

状态落在 ``~/.vangogh/preferences.meta.json``::

    {"version": 12, "hash": "<sha256>", "sync_enabled": true, "dirty": false,
     "last_pull_at": "...", "last_push_at": "...",
     "last_conflict_at": "...", "last_conflict_remote_path": ".../preferences.remote.md"}

子命令：
  pull                      拉一次远端并按上面的规则处理
  push                      把本地推到远端
  diff                      打印本地与服务端的差异（给模型看）
  resolve local|remote|merged [--file F]
                            解决分歧；merged 从 --file 或 stdin 读合并后的全文
  status                    打印 meta + 本地哈希 + 同步状态
  show                      打印当前偏好全文与字数
  set [--file F]            用新全文替换本地偏好并推送（全文从 --file 或 stdin 读）
  set-sync on|off           切开关
  cleanup                   清理旧版留下的带时间戳备份（pull 时也会顺带执行）

环境变量：VANGOGH_HOME、VANGOGH_GATEWAY_URL、VANGOGH_SOURCE_CLIENT（claude/codex/...）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from difflib import unified_diff
from pathlib import Path
from typing import Any

try:
    import fcntl  # type: ignore
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录的 vangogh_config / windows_compat

# Windows 兼容层（与本模块同目录）
try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

from vangogh_config import read_token, resolve_gateway_url  # type: ignore  # noqa: E402
from vangogh_config import vangogh_home as _vangogh_home  # type: ignore  # noqa: E402
from vangogh_http import post_json  # type: ignore  # noqa: E402
from vangogh_version import user_agent as _user_agent  # type: ignore  # noqa: E402

DEFAULT_SOURCE_CLIENT = "unknown"
USER_AGENT = _user_agent("sync-pref")
PREF_MAX_CHARS = 1000  # 与服务端 mcp_handlers._PREF_MAX_CHARS 一致
REMOTE_COPY = "preferences.remote.md"
LOCAL_BACKUP = "preferences.bak.md"
# 旧版每次冲突 / 覆盖都留一份带时间戳的文件，攒到上千个；cleanup 清掉它们。
_LEGACY_BACKUP_RE = re.compile(r"^preferences\.(remote|local)-\d{8}-\d{6}\.md$")
_EXAMPLE_LINE_RE = re.compile(r"^-\s*例[:：]")
_APPEND_MARK_RE = re.compile(r"^<!--\s*appended by data-collector\b.*-->$")
_HEADING_RE = re.compile(r"^(#{1,6})\s")
# 偏好梳理（prefs-tune）的本机状态：总开关、提醒节流、上次梳理时间。
# 不并进 preferences.meta.json：meta 是同步逻辑整份读改写的，会话启动钩子不持同步锁，
# 混在一起会把 version / hash 冲掉，造成假分歧。
TUNE_STATE = "preferences.tune.json"

EXIT_OK = 0
EXIT_DIVERGED = 2
EXIT_TOO_LARGE = 3
EXIT_ERROR = 4


def _now_iso() -> str:
    # plugin 脚本走系统 python3，可能 <3.11；保留 timezone.utc 写法。
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")  # noqa: UP017


def _paths() -> dict[str, Path]:
    home = _vangogh_home()
    return {
        "home": home,
        "pref": home / "preferences.md",
        "meta": home / "preferences.meta.json",
        "token": home / "token",
        "remote": home / REMOTE_COPY,
        "backup": home / LOCAL_BACKUP,
    }


def _source_client() -> str:
    return os.environ.get("VANGOGH_SOURCE_CLIENT", DEFAULT_SOURCE_CLIENT) or DEFAULT_SOURCE_CLIENT


def _read_meta(meta_path: Path) -> dict[str, Any]:
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"version": 0, "hash": "", "sync_enabled": True, "dirty": False}


def _write_meta(meta_path: Path, meta: dict[str, Any]) -> None:
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = meta_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, meta_path)


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def is_effectively_empty(content: str) -> bool:
    """空文件，或只有默认模板（标题 + 「- 例：…」示例行）都算没写过偏好。

    与注入用同一条规则（injectable）：「算不算有内容」只有一个定义，同步判定和注入不会各说各话。
    """
    return not injectable(content)


def injectable(content: str) -> str:
    """注入给模型的偏好正文：去掉模板示例行、data-collector 的追加标记和因此变空的小节标题。

    模板里的「- 例：…」是给人看的填写示范，原样注入会被模型当成用户真实偏好；
    append_pref 首次追加时会以模板作种子，所以示例行可能和真实内容混在同一份文件里。
    """
    lines = [
        ln.rstrip() for ln in content.splitlines()
        if not _EXAMPLE_LINE_RE.match(ln.strip()) and not _APPEND_MARK_RE.match(ln.strip())
    ]
    levels = [len(m.group(1)) if (m := _HEADING_RE.match(ln)) else 0 for ln in lines]
    keep: list[str] = []
    for i, line in enumerate(lines):
        if levels[i]:
            # 标题下（到下一个同级或更高级标题之前）没有正文，就不留这个标题
            body = False
            for j in range(i + 1, len(lines)):
                if levels[j] and levels[j] <= levels[i]:
                    break
                if not levels[j] and lines[j].strip():
                    body = True
                    break
            if not body:
                continue
        if not line.strip() and (not keep or not keep[-1].strip()):
            continue
        keep.append(line)
    return "\n".join(keep).strip()


def count_appended_blocks(content: str) -> int:
    """文件里 data-collector 追加块的个数（梳理后全文重写，标记消失，计数自然归零）。"""
    return sum(1 for ln in content.splitlines() if _APPEND_MARK_RE.match(ln.strip()))


def read_tune_state(home: Path) -> dict[str, Any]:
    try:
        data = json.loads((home / TUNE_STATE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def prefs_enabled(home: Path) -> bool:
    """个人偏好总开关。没设过（文件缺失 / 未决定）按开启处理，只有明确关闭才算关。"""
    return read_tune_state(home).get("enabled") is not False


DISABLED_NOTE = "个人偏好已关闭（/vangogh:prefs-tune on 可重新开启）"

# 总开关目前只有 Claude Code 插件有（scripts/pref_tune.py）。本文件两端共用、状态目录也共用，
# 所以下面的同步守卫只在「和 pref_tune.py 装在一起」时生效：用户在 Claude Code 关掉偏好，
# Codex 的同步、注入、记录都照旧。
_SWITCH_HERE = (Path(__file__).resolve().parent.parent / "pref_tune.py").is_file()


def _switched_off(home: Path) -> bool:
    return _SWITCH_HERE and not prefs_enabled(home)


def _sync_off_reason(p: dict[str, Path], meta: dict[str, Any]) -> str:
    """为什么现在不该和服务端同步；可以同步时返回空串。"""
    if _switched_off(p["home"]):
        return DISABLED_NOTE
    if not meta.get("sync_enabled", True):
        return "sync_enabled=false"
    return ""


def too_large(content: str) -> bool:
    return len(content.strip()) > PREF_MAX_CHARS


def _backup_local(p: dict[str, Path], local: str) -> None:
    """覆盖本地前留 1 份备份（只留最近一份，不再按时间戳累积）。"""
    if local and not is_effectively_empty(local):
        try:
            _atomic_write(p["backup"], local)
        except OSError:
            pass


def _clear_conflict(p: dict[str, Path], meta: dict[str, Any]) -> None:
    meta.pop("last_conflict_at", None)
    meta.pop("last_conflict_remote_path", None)
    try:
        p["remote"].unlink()
    except OSError:
        pass


def _call(tool: str, body: dict[str, Any], timeout: float = 10.0) -> tuple[int, dict[str, Any]]:
    """REST 调一个工具，返回 (HTTP 状态码, 响应体)；连不上时状态码为 0。

    HTTP 走共用的 vangogh_http（含 429 排队重试），这里只把结果适配成本模块的形状。
    """
    home = _vangogh_home()
    gateway, token = resolve_gateway_url("", home), read_token(home / "token")
    if not gateway or not token:
        return 0, {"error": {"code": "NO_GATEWAY_OR_TOKEN"}}
    res = post_json(f"{gateway}/mcp/v1/{tool}", token, body, timeout=timeout, user_agent=USER_AGENT)
    if res.kind == "config":
        return 0, {"error": {"code": "NO_GATEWAY_OR_TOKEN"}}
    if res.kind == "network":
        return 0, {"error": {"code": "NETWORK_ERROR", "message": res.detail}}
    if isinstance(res.body, dict):
        return res.status, res.body
    return res.status, {"error": {"code": "HTTP_ERROR", "message": res.detail or f"HTTP {res.status}"}}


def _err_code(resp: dict[str, Any]) -> str:
    err = resp.get("error")
    return str(err.get("code")) if isinstance(err, dict) else ""


def _fetch_server() -> tuple[int, dict[str, Any]]:
    """拉服务端全文（不带 local_version，保证拿到 content）。"""
    return _call("get_preference", {})


def has_divergence(home: Path) -> bool:
    """上次 pull 判出分歧且尚未解决（会话启动钩子据此提示模型）。"""
    meta = _read_meta(home / "preferences.meta.json")
    return bool(meta.get("last_conflict_remote_path")) and (home / REMOTE_COPY).is_file()


def divergence_notice(diff_cmd: str, resolve_cmd: str) -> str:
    """注入给模型的一段话：两套客户端共用措辞，只是命令不同。"""
    return (
        "## 个人偏好待合并\n"
        "本机与服务端保存的个人偏好不一致（两边都改过）。先回答用户本轮的问题，"
        f"然后运行 `{diff_cmd}` 查看差异：\n"
        "- 只是互补（各写了不同的习惯，没有互相矛盾）：合并成一份"
        f"（不超过 {PREF_MAX_CHARS} 字），从 stdin 传给 `{resolve_cmd} merged` 写回，"
        "再用一句话告诉用户合并了哪些内容；\n"
        "- 有互相矛盾的条目：把矛盾点逐条列给用户，按用户的选择执行 "
        f"`{resolve_cmd} local`、`{resolve_cmd} remote` 或 `{resolve_cmd} merged`。"
    )


def cleanup_legacy_backups(home: Path) -> int:
    """删掉旧版留下的 ``preferences.{remote,local}-<时间戳>.md``，返回删除个数。

    最新一份 local- 备份（那是用户自己写过的内容）在还没有 preferences.bak.md 时转存过去；
    remote- 的内容服务端都有，直接删。
    """
    try:
        legacy = sorted(f for f in home.iterdir() if _LEGACY_BACKUP_RE.match(f.name))
    except OSError:
        return 0
    if not legacy:
        return 0
    backup = home / LOCAL_BACKUP
    locals_ = [f for f in legacy if f.name.startswith("preferences.local-")]
    if locals_ and not backup.exists():
        try:
            os.replace(locals_[-1], backup)
            os.chmod(backup, 0o600)  # 改名会沿用旧文件的权限（旧版可能是 644）
            legacy.remove(locals_[-1])
        except OSError:
            pass
    removed = 0
    for f in legacy:
        try:
            f.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _push_content(p: dict[str, Path], meta: dict[str, Any], content: str, base_version: int) -> int:
    """把 content 推上去并更新 meta。冲突时转为一次 pull（可能得出分歧）。"""
    if too_large(content):
        meta["dirty"] = True
        _write_meta(p["meta"], meta)
        print(
            f"[sync-pref] 本地偏好超过 {PREF_MAX_CHARS} 字上限（现 {len(content.strip())} 字），"
            "请精简后再同步",
            file=sys.stderr,
        )
        return EXIT_TOO_LARGE
    status, resp = _call(
        "put_preference",
        {"content": content, "base_version": base_version, "source_client": _source_client()},
    )
    if status == 0:
        meta["dirty"] = True
        _write_meta(p["meta"], meta)
        print(f"[sync-pref] push 跳过：{_err_code(resp)}", file=sys.stderr)
        return EXIT_OK
    if status >= 400 and _err_code(resp) == "PREF_CONFLICT":
        # 服务端在我们拉取之后又变了：重新按规则判一次。
        return _pull(p, meta, allow_push=False)
    if status >= 400:
        meta["dirty"] = True
        _write_meta(p["meta"], meta)
        print(f"[sync-pref] push 失败 HTTP {status} code={_err_code(resp)}", file=sys.stderr)
        return EXIT_ERROR if _err_code(resp) == "PREF_TOO_LARGE" else EXIT_OK
    meta["version"] = int(resp.get("version", 0) or 0)
    meta["hash"] = _sha256_hex(content)
    meta["dirty"] = False
    meta["last_push_at"] = _now_iso()
    _clear_conflict(p, meta)
    _write_meta(p["meta"], meta)
    print(f"[sync-pref] push: ok (version={meta['version']})")
    return EXIT_OK


def _adopt_server(p: dict[str, Path], meta: dict[str, Any], local: str, content: str, version: int) -> int:
    if local != content:
        _backup_local(p, local)
        _atomic_write(p["pref"], content)
    meta["version"] = version
    meta["hash"] = _sha256_hex(content)
    meta["dirty"] = False
    _clear_conflict(p, meta)
    _write_meta(p["meta"], meta)
    print(f"[sync-pref] pull: 已同步到 version={version}")
    return EXIT_OK


def _pull(p: dict[str, Path], meta: dict[str, Any], allow_push: bool = True) -> int:
    local = _read_text(p["pref"])
    local_hash = _sha256_hex(local) if local else ""
    local_empty = is_effectively_empty(local)
    local_changed = bool(local) and not local_empty and local_hash != meta.get("hash")

    known_version = int(meta.get("version", 0) or 0)
    # 本地是空的（文件被删后钩子重建了默认模板）但以前同步过：带版本号去问只会得到 not_modified，
    # 服务端的内容永远拉不回来。这时不带版本号，强制取回全文。
    params = {} if (local_empty and known_version > 0) else {"local_version": known_version}
    status, resp = _call("get_preference", params)
    if status == 0:
        print(f"[sync-pref] pull 跳过：{_err_code(resp)}", file=sys.stderr)
        return EXIT_OK
    if status >= 400:
        print(f"[sync-pref] pull 失败 HTTP {status} code={_err_code(resp)}", file=sys.stderr)
        return EXIT_OK  # 不阻塞客户端使用

    meta["last_pull_at"] = _now_iso()
    meta["sync_enabled"] = bool(resp.get("sync_enabled", meta.get("sync_enabled", True)))
    if not meta["sync_enabled"]:
        _write_meta(p["meta"], meta)
        return EXIT_OK
    server_version = int(resp.get("version", 0) or 0)

    if resp.get("status") == "not_modified":
        # 服务端自上次同步后没变：本地改过就推上去。
        if local_changed and allow_push:
            return _push_content(p, meta, local, server_version)
        _write_meta(p["meta"], meta)
        return EXIT_OK

    server_content = resp.get("content", "") or ""
    server_hash = _sha256_hex(server_content) if server_content else ""

    if is_effectively_empty(server_content):
        # 服务端没有内容：本地有就推上去（一边为空直接同步）。
        if not local_empty and allow_push:
            return _push_content(p, meta, local, server_version)
        meta["version"] = server_version
        _write_meta(p["meta"], meta)
        return EXIT_OK

    if local_hash == server_hash:
        meta.update(version=server_version, hash=server_hash, dirty=False)
        _clear_conflict(p, meta)
        _write_meta(p["meta"], meta)
        return EXIT_OK

    if local_empty or not local_changed:
        # 本地没写过，或自上次同步后没改：直接用服务端的。
        return _adopt_server(p, meta, local, server_content, server_version)

    # 两边都有、都改过、且不同：分歧。只留一份远端副本，交给模型比对。
    _atomic_write(p["remote"], server_content)
    meta["dirty"] = True
    meta["last_conflict_at"] = _now_iso()
    meta["last_conflict_remote_path"] = str(p["remote"])
    _write_meta(p["meta"], meta)
    print(
        "[sync-pref] 本地与服务端的偏好不一致，需要比对后合并（sync_pref.py diff）",
        file=sys.stderr,
    )
    return EXIT_DIVERGED


def cmd_pull(_args: argparse.Namespace) -> int:
    p = _paths()
    removed = cleanup_legacy_backups(p["home"])
    if removed:
        print(f"[sync-pref] 已清理旧版遗留的偏好备份 {removed} 个", file=sys.stderr)
    meta = _read_meta(p["meta"])
    reason = _sync_off_reason(p, meta)
    if reason:
        print(f"[sync-pref] {reason}，跳过 pull", file=sys.stderr)
        return EXIT_OK
    return _pull(p, meta)


def cmd_push(_args: argparse.Namespace) -> int:
    p = _paths()
    meta = _read_meta(p["meta"])
    reason = _sync_off_reason(p, meta)
    if reason:
        print(f"[sync-pref] {reason}，跳过 push", file=sys.stderr)
        return EXIT_OK
    if meta.get("last_conflict_remote_path"):
        print("[sync-pref] 本地与服务端存在未解决的分歧，请先 diff / resolve", file=sys.stderr)
        return EXIT_DIVERGED
    content = _read_text(p["pref"])
    if is_effectively_empty(content):
        print("[sync-pref] 本地无偏好，无需 push", file=sys.stderr)
        return EXIT_OK
    if _sha256_hex(content) == meta.get("hash") and not meta.get("dirty"):
        return EXIT_OK
    return _push_content(p, meta, content, int(meta.get("version", 0) or 0))


def cmd_diff(_args: argparse.Namespace) -> int:
    p = _paths()
    if _switched_off(p["home"]):
        print(f"{DISABLED_NOTE}，不与服务端比对。")
        return EXIT_OK
    local = _read_text(p["pref"])
    status, resp = _fetch_server()
    if 200 <= status < 300:
        remote = resp.get("content", "") or ""
        source = f"服务端当前版本 version={resp.get('version')}"
    else:
        remote = _read_text(p["remote"])
        source = "上次拉取时保存的服务端副本（网关暂不可达）"
    if local == remote:
        print("本地与服务端偏好一致，无需处理。")
        return EXIT_OK
    print(f"# 偏好比对\n本地：{p['pref']}（{len(local.strip())} 字）\n服务端：{source}（{len(remote.strip())} 字）")
    print(f"上限：{PREF_MAX_CHARS} 字\n")
    print("## 差异（- 本地 / + 服务端）")
    print("".join(unified_diff(local.splitlines(True), remote.splitlines(True), fromfile="本地", tofile="服务端")))
    print("## 本地全文\n" + local.rstrip() + "\n")
    print("## 服务端全文\n" + remote.rstrip() + "\n")
    print(
        "## 处理方式\n"
        "- 两边只是互补（各写了不同的习惯、没有互相矛盾）：合并成一份，"
        "用 `resolve merged` 从 stdin 写入，再用一句话告诉用户合并了什么。\n"
        "- 有互相矛盾的条目：把矛盾点逐条列给用户，按用户的选择 `resolve local` / "
        "`resolve remote` / `resolve merged`。"
    )
    return EXIT_DIVERGED


def cmd_resolve(args: argparse.Namespace) -> int:
    p = _paths()
    if _switched_off(p["home"]):
        print(f"[sync-pref] {DISABLED_NOTE}，未写入", file=sys.stderr)
        return EXIT_OK
    meta = _read_meta(p["meta"])
    local = _read_text(p["pref"])
    status, resp = _fetch_server()
    if not 200 <= status < 300:
        print(f"[sync-pref] 无法读取服务端偏好（HTTP {status} {_err_code(resp)}），稍后再试", file=sys.stderr)
        return EXIT_ERROR
    remote = resp.get("content", "") or ""
    server_version = int(resp.get("version", 0) or 0)
    if args.choice == "local":
        content = local
    elif args.choice == "remote":
        content = remote
    else:
        content = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
    if not content.strip():
        print("[sync-pref] 合并结果为空，未写入", file=sys.stderr)
        return EXIT_ERROR
    if too_large(content):
        print(
            f"[sync-pref] 内容 {len(content.strip())} 字，超过 {PREF_MAX_CHARS} 字上限，请精简后再写入",
            file=sys.stderr,
        )
        return EXIT_TOO_LARGE
    if not content.endswith("\n"):
        content += "\n"
    version = server_version
    if content != remote:
        put_status, put_resp = _call(
            "put_preference",
            {"content": content, "base_version": server_version, "source_client": _source_client()},
        )
        if put_status == 0 or put_status >= 400:
            code = _err_code(put_resp)
            hint = "服务端刚刚又有改动，请重新 diff" if code == "PREF_CONFLICT" else "未写入，稍后再试"
            print(f"[sync-pref] 写入服务端失败（HTTP {put_status} {code}）：{hint}", file=sys.stderr)
            return EXIT_ERROR
        version = int(put_resp.get("version", server_version) or server_version)
    if content != local:
        _backup_local(p, local)
        _atomic_write(p["pref"], content)
    meta.update(version=version, hash=_sha256_hex(content), dirty=False, last_push_at=_now_iso())
    _clear_conflict(p, meta)
    _write_meta(p["meta"], meta)
    print(f"[sync-pref] 已解决，本地与服务端一致（version={version}）")
    return EXIT_OK


def cmd_show(_args: argparse.Namespace) -> int:
    """给模型看当前偏好全文与字数（/vangogh:prefs-edit 用）。"""
    p = _paths()
    content = _read_text(p["pref"])
    meta = _read_meta(p["meta"])
    print(f"# 个人偏好\n文件：{p['pref']}（{len(content.strip())} / {PREF_MAX_CHARS} 字）")
    if _switched_off(p["home"]):
        print(f"注意：{DISABLED_NOTE}。关闭期间改了也不会生效，先告诉用户这一点。")
    if meta.get("last_conflict_remote_path"):
        print("注意：本机与服务端存在未解决的分歧，先运行 /vangogh:prefs-resolve。")
    print("同步：" + ("开启" if meta.get("sync_enabled", True) else "关闭"))
    print("\n## 当前全文\n" + (content.rstrip() or "（空）"))
    return EXIT_OK


def cmd_set(args: argparse.Namespace) -> int:
    """用新全文替换本地偏好（留 1 份备份）并推送。内容从 --file 或 stdin 读。"""
    p = _paths()
    content = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
    if not content.strip():
        print("[sync-pref] 内容为空，未写入", file=sys.stderr)
        return EXIT_ERROR
    if too_large(content):
        print(
            f"[sync-pref] 内容 {len(content.strip())} 字，超过 {PREF_MAX_CHARS} 字上限，请精简后再写入",
            file=sys.stderr,
        )
        return EXIT_TOO_LARGE
    if not content.endswith("\n"):
        content += "\n"
    local = _read_text(p["pref"])
    if content != local:
        _backup_local(p, local)
        _atomic_write(p["pref"], content)
    print(f"[sync-pref] 已写入本地偏好（{len(content.strip())} 字）")
    meta = _read_meta(p["meta"])
    reason = _sync_off_reason(p, meta)
    if reason == DISABLED_NOTE:
        print(f"[sync-pref] {DISABLED_NOTE}：已存到本地，不注入会话、不同步")
    if reason or meta.get("last_conflict_remote_path"):
        return EXIT_OK
    return _push_content(p, meta, content, int(meta.get("version", 0) or 0))


def cmd_status(_args: argparse.Namespace) -> int:
    p = _paths()
    meta = _read_meta(p["meta"])
    content = _read_text(p["pref"])
    local_hash = _sha256_hex(content) if content else ""
    out = dict(meta)
    out["local_chars"] = len(content.strip())
    out["max_chars"] = PREF_MAX_CHARS
    out["local_hash"] = local_hash
    out["diverged"] = bool(meta.get("last_conflict_remote_path"))
    out["in_sync"] = bool(meta.get("hash") and meta["hash"] == local_hash and not meta.get("dirty"))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_set_sync(args: argparse.Namespace) -> int:
    enabled = args.value == "on"
    p = _paths()
    status, _resp = _call("set_preference_sync", {"enabled": enabled, "source_client": _source_client()})
    meta = _read_meta(p["meta"])
    meta["sync_enabled"] = enabled
    _write_meta(p["meta"], meta)
    label = "偏好同步：" + ("开启" if enabled else "关闭")
    if status == 0:
        print(f"[sync-pref] {label}（本地已切换；网关不可达，待下次同步生效）")
    elif status >= 400:
        print(f"[sync-pref] {label}（本地已切换；服务端返回 HTTP {status}）", file=sys.stderr)
    else:
        print(f"[sync-pref] {label}（已与服务端同步）")
    if enabled and status != 0:
        return cmd_pull(args)
    return EXIT_OK


def cmd_cleanup(_args: argparse.Namespace) -> int:
    removed = cleanup_legacy_backups(_paths()["home"])
    print(f"[sync-pref] 已清理旧版遗留的偏好备份 {removed} 个")
    return EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sync_pref")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pull").set_defaults(func=cmd_pull)
    sub.add_parser("push").set_defaults(func=cmd_push)
    sub.add_parser("diff").set_defaults(func=cmd_diff)
    resolve = sub.add_parser("resolve")
    resolve.add_argument("choice", choices=("local", "remote", "merged"))
    resolve.add_argument("--file", default="", help="merged 时合并结果所在文件；缺省读 stdin")
    resolve.set_defaults(func=cmd_resolve)
    sub.add_parser("status").set_defaults(func=cmd_status)
    sub.add_parser("show").set_defaults(func=cmd_show)
    set_cmd = sub.add_parser("set")
    set_cmd.add_argument("--file", default="", help="新全文所在文件；缺省读 stdin")
    set_cmd.set_defaults(func=cmd_set)
    set_sync = sub.add_parser("set-sync")
    set_sync.add_argument("value", choices=("on", "off"))
    set_sync.set_defaults(func=cmd_set_sync)
    sub.add_parser("cleanup").set_defaults(func=cmd_cleanup)
    return parser


def main(argv: list[str]) -> int:
    force_utf8_io()
    args = _build_parser().parse_args(argv[1:])
    # 全局互斥锁：避免 bootstrap + append_pref 并发 push 把 meta 写乱
    p = _paths()
    p["home"].mkdir(parents=True, exist_ok=True)
    with open(p["home"] / ".sync_pref.lock", "w") as lock_fp:
        if fcntl is not None:
            try:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
            except OSError:
                pass
        return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
