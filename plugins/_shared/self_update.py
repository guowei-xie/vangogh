#!/usr/bin/env python3
"""self_update —— 客户端插件包的自动更新器。

背景：角色包内容每次会话都会自动更新（bootstrap 比对 current_version），但**承载能力的
代码本体**（commands / skills / hooks / bootstrap 自身 / MCP 配置）历来只在 bootstrap 末尾
往 stderr 打一句「有新版本可用，请重新安装」——用户基本看不见，实际靠人挨个通知。本模块补上
这条链路。

为什么能做到「换目录 = 升级」：install-desktop.sh 把插件装在 ``~/.vangogh/plugin``，并以
``directory`` 型 marketplace（vangogh-internal）登记进 ~/.claude/settings.json，Claude Code
直接从该目录加载（没有 cache 拷贝）。所以整目录替换即完成升级，不必碰 settings.json，也不必
依赖 ``claude plugin update``（那条路要 TTY，headless / 桌面端不可靠）。

为什么必须「整目录 rename」而不是原地解压覆盖：bootstrap.sh / session-start.sh 是 bash 边读
边执行的，覆盖正在执行的脚本文件会让 shell 读到错位的字节流。目录 rename 是同文件系统内的
原子操作，运行中的进程持有旧 inode，改名后继续安全读取。

子命令（互斥）：
  --check           只比对并打印本地/远端版本与 staging 状态，不下载、不改任何文件
  --auto            prepare + apply 一次做完（挂 bootstrap 末尾）。下载校验完当场换上，并留下
                    「完全退出并重新打开后生效」的提示，本轮会话就告诉用户——以前要隔一个会话才换包、
                    再重启一次才生效，前两步用户都不知情
  --prepare         只检测 + 下载校验 + 解压 staging + 预烘焙 + 打 ready 标记（不交换）
  --apply-if-ready  若有 ready 标记则原子交换目录（session-start.sh 最开头兜底：上次没换成的包在这里换）
  --now             同 --auto，但不受开关和「跳过版本」限制，供 /vangogh:update 手动触发
  --rollback        把上一版 plugin.prev 换回来，并记下「跳过这个版本」，避免下次会话又自动升回去

设计约束：
- **所有输出走 stderr**。session-start.sh 的 stdout 是 additional-system-instructions 注入通道，
  往那里写一个字都会污染模型上下文。
- **失败即 no-op**：任何一步出错都不动现有安装，只打一行 stderr，退出码恒为 0（--check 除外），
  绝不阻断 bootstrap 既有的 0/1/2 语义。
- ``VANGOGH_AUTO_UPDATE=0`` 关闭自动路径（--auto / --prepare / --apply-if-ready），手动路径不受限。
- **加锁**：prepare / apply / rollback 都先拿 ``.staging/update.lock``，拿不到就跳过（另一个窗口
  正在更新），不等待。以前两个窗口同时启动会互相删对方解压了一半的目录和备份。
- **只接受 https**（localhost / 127.0.0.1 例外，给开发环境）；服务端没给 sha256 时拒绝更新。

环境变量：
  VANGOGH_HOME            本地状态根（默认 ~/.vangogh）
  VANGOGH_GATEWAY_URL     网关 URL（也从 ~/.vangogh/env 兜底解析）
  VANGOGH_AUTO_UPDATE     设为 0/false/no 关闭自动更新
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录的共享模块

try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

import vangogh_config  # noqa: E402  # type: ignore
from vangogh_version import is_newer, plugin_version, user_agent  # noqa: E402  # type: ignore

USER_AGENT = user_agent("self-update")
DOWNLOAD_TIMEOUT = 60
META_TIMEOUT = 8

# 每个客户端的发布物坐标。新客户端接入只需在这里加一行 + 在其 bootstrap 里调用。
KINDS: dict[str, dict[str, Any]] = {
    "claude": {
        "download_path": "claude-plugin",
        "tar_name": "vangogh-plugin-latest.tar.gz",
        "default_dir": "plugin",
        # 与 install-desktop.sh 的解压后健全性检查同一份清单：缺任一即认为归档不完整。
        # 根目录的 plugin.json 是给旧版更新器看的兼容副本，新版只认官方位置。
        "required": (
            ".claude-plugin/plugin.json",
            ".claude-plugin/marketplace.json",
            ".mcp.json",
            "defaults/preferences.md",
            "scripts/render_mcp_config.py",
            "scripts/mcp_headers.sh",  # 缺它 MCP 请求不带 token，换上后取数全挂
            "scripts/bootstrap.sh",
        ),
    },
}


def emit(msg: str) -> None:
    """所有日志走 stderr —— stdout 是 hook 的注入通道，不能碰。"""
    print(f"[vangogh update] {msg}", file=sys.stderr)


def auto_update_enabled() -> bool:
    raw = (os.environ.get("VANGOGH_AUTO_UPDATE") or "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def secure_gateway(url: str) -> bool:
    """更新包只走 https；本机地址例外（开发环境常配 http://127.0.0.1）。"""
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme == "https" or (parsed.scheme == "http" and (parsed.hostname or "") in _LOCAL_HOSTS)


def http_get(url: str, timeout: int) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return resp.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return None


def fetch_remote_meta(gateway_url: str, download_path: str) -> dict[str, Any] | None:
    """读发布目录里的 plugin-version.json（build_plugin_release.sh 产出，含 sha256）。"""
    raw = http_get(f"{gateway_url}/download/{download_path}/plugin-version.json", META_TIMEOUT)
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_required(root: Path, required: tuple[str, ...]) -> str:
    """返回第一个缺失的相对路径；全齐返回空串。"""
    for rel in required:
        if not (root / rel).exists():
            return rel
    return ""


def extract_tar(tar_path: Path, dest: Path) -> bool:
    """用系统 tar 解压（--strip-components=1），与两端安装器保持同一行为。

    Windows 10+ 自带 bsdtar，install-desktop.ps1 已依赖它，这里不再引入 tarfile 分支。
    """
    dest.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            ["tar", "-xzf", str(tar_path), "--strip-components=1", "-C", str(dest)],
            capture_output=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        emit(f"解压失败：{exc}")
        return False
    if proc.returncode != 0:
        emit(f"解压失败（tar 退出码 {proc.returncode}）：{proc.stderr.decode('utf-8', 'replace').strip()}")
        return False
    return True


# 会话启动时生成进插件目录的角色技能（scripts/role_skills.py 写出，目录名带这个前缀）。
ROLE_SKILL_PREFIX = "vangogh-role-"


def prebake(staging: Path, home: Path, gateway_url: str, kind: str, plugin_dir: Path | None = None) -> None:
    """把 staging 烘焙成「换上去即可用」的状态。

    - .mcp.json：发布包里已是构建时写好的真实地址；安装时用 --gateway-url 换过地址的，
      这里照本机地址再写一次 url（只写 url，token 由 headersHelper 连接时现取，不落盘）。
    - agents/data-collector.md：换成网关下发的最新版（运营已停用时缓存不存在，就用包里自带的）。
    - skills/vangogh-role-*：角色技能由会话启动钩子生成在插件目录里，换目录会把它们一起换掉，
      所以从现役目录拷过去，换上后第一个会话就能用。

    最佳努力：失败只提示，不影响交换（下次会话启动时仍会自愈）。
    """
    render = staging / "scripts" / "render_mcp_config.py"
    if render.is_file() and gateway_url:
        try:
            proc = subprocess.run(
                [
                    sys.executable, str(render),
                    "--target", "plugin",
                    "--plugin-dir", str(staging),
                    "--gateway-url", gateway_url,
                ],
                capture_output=True,
                timeout=30,
                env={**os.environ, "VANGOGH_HOME": str(home)},
            )
            if proc.returncode != 0:
                emit("预写 MCP 地址失败，升级后首个会话可能需要 /vangogh:doctor --fix")
        except (OSError, subprocess.SubprocessError):
            emit("预写 MCP 地址异常，升级后首个会话可能需要 /vangogh:doctor --fix")

    if kind != "claude":
        return
    dc_cache = home / "cache" / "system-agent-data-collector.md"
    if dc_cache.is_file():
        try:
            (staging / "agents").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dc_cache, staging / "agents" / "data-collector.md")
        except OSError:
            emit("预置 data-collector.md 失败，下次会话由 bootstrap 自愈")
    if plugin_dir is not None and (plugin_dir / "skills").is_dir():
        for src in (plugin_dir / "skills").glob(ROLE_SKILL_PREFIX + "*"):
            dst = staging / "skills" / src.name
            if not src.is_dir() or src.is_symlink() or dst.exists():
                continue
            try:
                shutil.copytree(src, dst)
            except OSError:
                emit(f"预置角色技能 {src.name} 失败，下次会话启动时重新生成")


def staging_root(home: Path) -> Path:
    path = home / ".staging"
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def ready_marker(home: Path, kind: str) -> Path:
    return staging_root(home) / f"{kind}.ready.json"


def read_ready(home: Path, kind: str) -> dict[str, Any] | None:
    marker = ready_marker(home, kind)
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def ready_path(ready: dict[str, Any]) -> Path | None:
    """从 ready 标记里取 staging 路径。空串会被 Path 解成 '.'，必须先判空。"""
    raw = str(ready.get("path") or "").strip()
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_dir() else None


def skip_file(home: Path, kind: str) -> Path:
    return staging_root(home) / f"skip-{kind}.json"


def skipped_version(home: Path, kind: str) -> str:
    try:
        return str(json.loads(skip_file(home, kind).read_text(encoding="utf-8")).get("version") or "")
    except (OSError, json.JSONDecodeError, AttributeError):
        return ""


def remember_skip(home: Path, kind: str, version: str) -> None:
    """回滚后记下被回滚的版本：自动更新遇到它就跳过，直到服务端发了别的版本。"""
    try:
        skip_file(home, kind).write_text(
            json.dumps({"version": version, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


@contextmanager
def update_lock(home: Path) -> Iterator[bool]:
    """非阻塞文件锁：拿到 yield True；另一个进程正持有则 yield False（调用方直接跳过）。"""
    path = staging_root(home) / "update.lock"
    handle = open(path, "a+")  # noqa: SIM115 - 锁文件随上下文关闭
    locked = False
    try:
        try:
            if os.name == "nt":
                import msvcrt  # type: ignore

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl  # type: ignore

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError:
            locked = False
        yield locked
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt  # type: ignore

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl  # type: ignore

                    fcntl.flock(handle, fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def prune_orphan_staging(home: Path, kind: str, keep: Path | None) -> None:
    """清掉没被 ready 标记引用、超过 1 天的旧 staging 目录（必须在持锁时调用）。"""
    cutoff = time.time() - 86400
    for child in staging_root(home).glob(f"{kind}-*"):
        if not child.is_dir() or child.is_symlink() or (keep is not None and child == keep):
            continue
        try:
            if child.stat().st_mtime < cutoff:
                rmtree_quiet(child)
        except OSError:
            pass


#: 告知文件首行的标记：换包成功、只差重启。session-start.sh 见到它会让 AI 先停下来请用户
#: 选「现在重启 / 先继续」，而不只是说一句；其它告知（回滚）没有标记，沿用「开头说一句」。
APPLIED_MARK = "[applied]"


def write_notice(home: Path, text: str, *, applied: bool = False) -> None:
    """留给 session-start.sh 消费（读完即删）。

    applied=True 的「新版已换上」告知它直接丢弃：换包只发生在新开会话的启动阶段，不提示用户。
    其余告知（例如回滚）它写进角色技能的「本机说明」段，用到插件时 AI 在回复结尾提一句。
    """
    cache = home / "cache"
    if applied:
        text = APPLIED_MARK + "\n" + text
    try:
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "update-notice.txt").write_text(text + "\n", encoding="utf-8")
    except OSError:
        pass


def rmtree_quiet(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def swap_dir(plugin_dir: Path, staging: Path) -> bool:
    """原子交换：plugin → plugin.prev，staging → plugin。失败则把 prev 移回。"""
    prev = plugin_dir.parent / f"{plugin_dir.name}.prev"
    rmtree_quiet(prev)
    try:
        os.rename(plugin_dir, prev)
    except OSError as exc:
        # Windows 上目录被占用会走到这里：保留 staging，下次再试。
        emit(f"目录交换失败（旧目录不可重命名）：{exc}；可稍后执行 /vangogh:update 重试")
        return False
    try:
        os.rename(staging, plugin_dir)
    except OSError as exc:
        emit(f"目录交换失败（新目录就位失败）：{exc}；已回滚到原版本")
        try:
            os.rename(prev, plugin_dir)
        except OSError:
            emit(f"严重：回滚失败，插件目录暂在 {prev}，请手工改名回 {plugin_dir}")
        return False
    return True


def do_prepare(args: argparse.Namespace, ctx: dict[str, Any], *, auto: bool) -> bool:
    """下载 + 校验 + 解压 + 预烘焙 + 打 ready 标记。返回是否准备好了新版本。调用方须持锁。"""
    home, plugin_dir, spec, kind = ctx["home"], ctx["plugin_dir"], ctx["spec"], ctx["kind"]
    gateway_url = ctx["gateway_url"]

    if auto and not auto_update_enabled():
        return False
    if not gateway_url:
        if not auto:
            emit("未能解析网关地址（VANGOGH_GATEWAY_URL / ~/.vangogh/env），无法检查更新")
        return False
    if not secure_gateway(gateway_url):
        emit(f"网关地址不是 https（{gateway_url}），为防更新包被篡改，不做自动更新；请联系运营确认地址")
        return False

    local_ver = plugin_version(plugin_dir)
    if not local_ver:
        emit(f"读不到本地版本（{plugin_dir}/.claude-plugin/plugin.json），跳过更新")
        return False

    meta = fetch_remote_meta(gateway_url, spec["download_path"])
    if not meta:
        if not auto:
            emit("网关不可达或无版本文件，跳过更新")
        return False
    remote_ver = str(meta.get("version") or "")
    if not remote_ver:
        emit("服务端版本文件格式异常，跳过更新")
        return False
    if remote_ver == local_ver:
        if not auto:
            emit(f"已是最新（{local_ver}）")
        return False
    # 只升不降：服务端版本比本地低（发布回退、本地装了未发布的新版）时不动。
    # 真要回退一个坏版本，用更高的版本号重新发布旧内容。
    newer = is_newer(remote_ver, local_ver)
    if newer is None:
        emit(f"版本号无法比较（本地 {local_ver}，服务端 {remote_ver}），跳过更新")
        return False
    if not newer:
        if not auto:
            emit(f"服务端版本 {remote_ver} 低于本地 {local_ver}，不降级")
        return False
    if auto and remote_ver == skipped_version(home, kind):
        # 用户回滚过这个版本：不再自动升回去，等服务端发了别的版本再说。手动 --now 不受限。
        return False
    expected_sha = str(meta.get("sha256") or "")
    if not expected_sha:
        emit("服务端未提供 sha256，无法校验更新包，放弃本次更新")
        return False

    # 已经为同一版本准备好过 staging，就不重复下载。
    ready = read_ready(home, kind)
    if ready and ready.get("version") == remote_ver and ready_path(ready) is not None:
        return True

    emit(f"发现新版本 {local_ver} → {remote_ver}，开始下载")
    tar_url = f"{gateway_url}/download/{spec['download_path']}/{spec['tar_name']}"
    payload = http_get(tar_url, DOWNLOAD_TIMEOUT)
    if not payload:
        emit(f"下载失败：{tar_url}")
        ctx["failed"] = True
        return False

    root = staging_root(home)
    staging = root / f"{kind}-{remote_ver}"
    rmtree_quiet(staging)
    tmp_tar = Path(tempfile.mkstemp(prefix=f"{kind}-", suffix=".tar.gz", dir=str(root))[1])
    try:
        tmp_tar.write_bytes(payload)
        actual = sha256_file(tmp_tar)
        if actual != expected_sha:
            emit(f"下载物校验失败（sha256 不符），放弃本次更新：{actual[:12]}… != {expected_sha[:12]}…")
            ctx["failed"] = True
            return False
        if not extract_tar(tmp_tar, staging):
            rmtree_quiet(staging)
            ctx["failed"] = True
            return False
    finally:
        try:
            tmp_tar.unlink()
        except OSError:
            pass

    missing = check_required(staging, spec["required"])
    if missing:
        emit(f"归档不完整（缺 {missing}），放弃本次更新")
        rmtree_quiet(staging)
        ctx["failed"] = True
        return False

    prebake(staging, home, gateway_url, kind, plugin_dir)

    marker = ready_marker(home, kind)
    try:
        marker.write_text(
            json.dumps(
                {"version": remote_ver, "from_version": local_ver, "path": str(staging)},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        emit(f"写 ready 标记失败：{exc}")
        rmtree_quiet(staging)
        return False

    emit(f"新版本 {remote_ver} 已下载并校验完毕")
    return True


def do_apply(ctx: dict[str, Any], *, auto: bool) -> bool:
    """把 ready 的 staging 换成正式目录。调用方须持锁。"""
    home, plugin_dir, spec, kind = ctx["home"], ctx["plugin_dir"], ctx["spec"], ctx["kind"]

    if auto and not auto_update_enabled():
        return False
    ready = read_ready(home, kind)
    if not ready:
        return False
    staging = ready_path(ready)
    version = str(ready.get("version") or "")
    from_version = str(ready.get("from_version") or "")
    if staging is None:
        try:
            ready_marker(home, kind).unlink()
        except OSError:
            pass
        return False

    def discard(reason: str) -> bool:
        emit(reason)
        rmtree_quiet(staging)
        try:
            ready_marker(home, kind).unlink()
        except OSError:
            pass
        return False

    # 交换前再验一次：上次预烘焙可能半途失败，或目录被人动过。
    missing = check_required(staging, spec["required"])
    if missing:
        return discard(f"待生效包不完整（缺 {missing}），已丢弃")
    # 待生效包是为「当时的本地版本」准备的。期间用户重装过（版本变了），或它并不比现在新，
    # 就不能再换上，否则会把插件悄悄换回旧版。
    current = plugin_version(plugin_dir)
    if (from_version and current and from_version != current) or not is_newer(version, current):
        return discard(f"待生效包（{from_version or '?'} → {version or '?'}）与当前版本 {current or '未知'} 对不上，已丢弃")

    if not swap_dir(plugin_dir, staging):
        return False

    try:
        ready_marker(home, kind).unlink()
    except OSError:
        pass

    label = f"{from_version} → {version}" if from_version else version
    emit(f"插件已更新：{label}")
    write_notice(
        home,
        f"vangogh 插件新版已就绪（{label}）：请完全退出并重新打开 Claude Code 后生效"
        "（桌面 App 要整体退出，不是关窗口）。",
        applied=True,
    )
    return True


def do_check(ctx: dict[str, Any]) -> int:
    home, plugin_dir, spec, kind = ctx["home"], ctx["plugin_dir"], ctx["spec"], ctx["kind"]
    gateway_url = ctx["gateway_url"]
    local_ver = plugin_version(plugin_dir) or "未知"
    emit(f"本地版本：{local_ver}（{plugin_dir}）")
    if not auto_update_enabled():
        emit("自动更新已关闭（VANGOGH_AUTO_UPDATE=0）；/vangogh:update 仍可手动更新")
    if not gateway_url:
        emit("未能解析网关地址，无法查询服务端版本")
        return 1
    if not secure_gateway(gateway_url):
        emit(f"网关地址不是 https（{gateway_url}），自动更新不会生效")
    meta = fetch_remote_meta(gateway_url, spec["download_path"])
    if not meta:
        emit("网关不可达或无版本文件")
        return 1
    remote_ver = str(meta.get("version") or "未知")
    emit(f"服务端版本：{remote_ver}（构建于 {meta.get('built_at', '未知')}）")
    ready = read_ready(home, kind)
    if ready:
        emit(f"待生效：{ready.get('version')}（下次会话启动时自动换上，或现在执行 /vangogh:update）")
    skipped = skipped_version(home, kind)
    if skipped and skipped == remote_ver:
        emit(f"版本 {skipped} 你回滚过，自动更新会跳过它；确要升级执行 /vangogh:update")
    newer = is_newer(remote_ver, local_ver)
    if remote_ver == local_ver:
        emit("结论：已是最新")
    elif newer:
        emit("结论：有新版本，执行 /vangogh:update 立即更新")
    elif newer is None:
        emit("结论：版本号无法比较，不会自动更新")
    else:
        emit("结论：服务端版本比本地低，不会降级")
    return 0


def do_rollback(ctx: dict[str, Any]) -> int:
    plugin_dir, home, kind = ctx["plugin_dir"], ctx["home"], ctx["kind"]
    prev = plugin_dir.parent / f"{plugin_dir.name}.prev"
    if not prev.is_dir():
        emit(f"没有可回滚的上一版本（{prev} 不存在）")
        return 1
    bad_ver = plugin_version(plugin_dir)
    trash = plugin_dir.parent / f"{plugin_dir.name}.rollback-tmp"
    rmtree_quiet(trash)
    try:
        os.rename(plugin_dir, trash)
    except OSError as exc:
        emit(f"回滚失败：{exc}")
        return 1
    try:
        os.rename(prev, plugin_dir)
    except OSError as exc:
        # 第二步失败必须把第一步改回去，否则插件目录就没了。
        try:
            os.rename(trash, plugin_dir)
            emit(f"回滚失败，已保持当前版本不变：{exc}")
        except OSError as exc2:
            emit(f"回滚失败且未能恢复，请手动把 {trash} 改名为 {plugin_dir}：{exc2}")
        return 1
    rmtree_quiet(trash)
    if bad_ver:
        remember_skip(home, kind, bad_ver)
    ver = plugin_version(plugin_dir) or "未知"
    emit(f"已回滚到上一版本（{ver}），请完全重启客户端生效；自动更新会跳过 {bad_ver or '被回滚的版本'}")
    write_notice(home, f"vangogh 插件已回滚到 {ver}，需完全重启客户端后生效。")
    return 0


def is_source_checkout(plugin_dir: Path, home: Path) -> bool:
    """插件目录是不是开发者的源码目录：在某个 git 工作树里，且不在 VANGOGH_HOME 下。

    从源码树直接跑 bootstrap 时 plugin_dir 就是仓库里的插件目录，自更新会把它改名成 .prev。
    安装在 VANGOGH_HOME 下的正式副本不受影响（即使用户把整个主目录纳入了 git）。
    """
    try:
        resolved, home_resolved = plugin_dir.resolve(), home.resolve()
    except OSError:
        return False
    if resolved == home_resolved or home_resolved in resolved.parents:
        return False
    return any((parent / ".git").exists() for parent in (resolved, *resolved.parents))


def build_context(args: argparse.Namespace) -> dict[str, Any]:
    home = Path(args.vangogh_home) if args.vangogh_home else vangogh_config.vangogh_home()
    spec = KINDS[args.kind]
    if args.plugin_dir:
        plugin_dir = Path(args.plugin_dir)
    else:
        plugin_dir = Path(os.environ.get("VANGOGH_PLUGIN_DIR") or (home / spec["default_dir"]))
    return {
        "home": home,
        "plugin_dir": plugin_dir,
        "spec": spec,
        "kind": args.kind,
        "gateway_url": vangogh_config.resolve_gateway_url(args.gateway_url, home),
    }


def main(argv: list[str] | None = None) -> int:
    force_utf8_io()
    parser = argparse.ArgumentParser(description="vangogh 客户端插件自更新")
    parser.add_argument("--kind", choices=sorted(KINDS), default="claude")
    parser.add_argument("--plugin-dir", default="", help="已安装插件目录；缺省 $VANGOGH_HOME/<kind 默认目录>")
    parser.add_argument("--gateway-url", default="", help="网关地址；缺省查环境变量 / env 文件")
    parser.add_argument("--vangogh-home", default="", help="本地状态根；缺省 $VANGOGH_HOME 或 ~/.vangogh")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="只报版本差异，不改任何文件")
    action.add_argument("--auto", action="store_true", help="下载校验后当场换上（自动路径，挂 bootstrap）")
    action.add_argument("--prepare", action="store_true", help="只下载并准备新版本，不交换")
    action.add_argument("--apply-if-ready", action="store_true", help="有待生效包则原子交换（自动路径）")
    action.add_argument("--now", action="store_true", help="立即检查 + 下载 + 生效（手动路径）")
    action.add_argument("--rollback", action="store_true", help="回滚到上一版本")
    args = parser.parse_args(argv)

    ctx = build_context(args)
    plugin_dir = ctx["plugin_dir"]

    if args.check:
        return do_check(ctx)

    if not args.rollback and not plugin_dir.is_dir():
        emit(f"插件目录不存在：{plugin_dir}，跳过更新")
        return 0

    if is_source_checkout(plugin_dir, ctx["home"]):
        if args.now or args.rollback:
            emit(f"{plugin_dir} 是源码目录（git 工作树），不做自动更新或回滚；请用 git 管理它")
            return 1
        return 0

    with update_lock(ctx["home"]) as locked:
        if not locked:
            emit("另一个会话正在更新插件，本次跳过")
            return 1 if (args.rollback or args.now) else 0
        if args.rollback:
            return do_rollback(ctx)
        ready = read_ready(ctx["home"], ctx["kind"])
        prune_orphan_staging(ctx["home"], ctx["kind"], ready_path(ready) if ready else None)
        if args.prepare:
            do_prepare(args, ctx, auto=True)
            return 0
        if args.apply_if_ready:
            do_apply(ctx, auto=True)
            return 0
        auto = bool(args.auto)
        # --auto：自动路径（受开关和跳过版本限制）；--now：手动路径，不受限。
        if do_prepare(args, ctx, auto=auto):
            if do_apply(ctx, auto=auto) and not auto:
                emit("请完全退出并重新打开 Claude Code 后生效。")
        elif not auto and ctx.get("failed"):
            # 手动更新时，包下载 / 校验 / 完整性出问题要让调用方看得出来；
            # 「已是最新」「不降级」不算失败。自动路径一律 0，不能影响会话启动。
            return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
