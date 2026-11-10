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
  --prepare         检测新版本 → 下载校验 → 解压 staging → 预烘焙 → 打 ready 标记（挂 bootstrap 末尾）
  --apply-if-ready  若有 ready 标记则原子交换目录（挂 session-start.sh 最开头，早于 bootstrap）
  --now             prepare + apply 一次做完，供 /vangogh:update 手动触发
  --rollback        把上一版 plugin.prev 换回来

设计约束：
- **所有输出走 stderr**。session-start.sh 的 stdout 是 additional-system-instructions 注入通道，
  往那里写一个字都会污染模型上下文。
- **失败即 no-op**：任何一步出错都不动现有安装，只打一行 stderr，退出码恒为 0（--check 除外），
  绝不阻断 bootstrap 既有的 0/1/2 语义。
- ``VANGOGH_AUTO_UPDATE=0`` 关闭自动路径（--prepare / --apply-if-ready），手动路径不受限。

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
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

USER_AGENT = "vangogh-self-update/0.1.0"
DOWNLOAD_TIMEOUT = 60
META_TIMEOUT = 8

# 每个客户端的发布物坐标。codex / openclaw 后续接入只需在这里加一行 + 在其 bootstrap 里调用。
KINDS: dict[str, dict[str, Any]] = {
    "claude": {
        "download_path": "claude-plugin",
        "tar_name": "vangogh-plugin-latest.tar.gz",
        "version_file": "plugin.json",
        "default_dir": "plugin",
        # 与 install-desktop.sh 的解压后健全性检查同一份清单：缺任一即认为归档不完整。
        "required": (
            "plugin.json",
            ".claude-plugin/marketplace.json",
            ".mcp.json",
            "defaults/preferences.md",
            "scripts/render_mcp_config.py",
            "scripts/bootstrap.sh",
        ),
    },
    "codex": {
        "download_path": "codex-plugin",
        "tar_name": "vangogh-codex-plugin-latest.tar.gz",
        "version_file": ".codex-plugin/plugin.json",
        "default_dir": "codex-plugin",
        "required": (
            ".codex-plugin/plugin.json",
            ".mcp.json",
            "scripts/bootstrap.sh",
        ),
    },
}


def emit(msg: str) -> None:
    """所有日志走 stderr —— stdout 是 hook 的注入通道，不能碰。"""
    print(f"[vangogh update] {msg}", file=sys.stderr)


def vangogh_home() -> Path:
    home = os.environ.get("VANGOGH_HOME") or os.path.join(
        os.environ.get("HOME", str(Path.home())), ".vangogh"
    )
    return Path(home)


def auto_update_enabled() -> bool:
    raw = (os.environ.get("VANGOGH_AUTO_UPDATE") or "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def normalize_gateway_url(url: str) -> str:
    """与 render_mcp_config.normalize_gateway_url 对齐：去空白/尾斜杠、补 scheme。"""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    return url


def resolve_gateway_url(arg_url: str, home: Path) -> str:
    """优先级：命令行参数 > 环境变量 > ~/.vangogh/env 字面量。"""
    for candidate in (arg_url, os.environ.get("VANGOGH_GATEWAY_URL", "")):
        norm = normalize_gateway_url(candidate)
        if norm:
            return norm
    env_path = home / "env"
    if not env_path.is_file():
        return ""
    try:
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if not line.startswith("VANGOGH_GATEWAY_URL="):
            continue
        value = line[len("VANGOGH_GATEWAY_URL="):].strip()
        if value and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1]
        if "$(" in value or "${" in value:
            continue
        return normalize_gateway_url(value)
    return ""


def read_local_version(plugin_dir: Path, version_file: str) -> str:
    """插件版本读 plugin.json 的 version；纯文本 VERSION 文件取首行非空。"""
    path = plugin_dir / version_file
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    if path.suffix == ".json":
        try:
            return str(json.loads(text).get("version") or "")
        except (json.JSONDecodeError, AttributeError):
            return ""
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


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


def prebake(staging: Path, home: Path, gateway_url: str, kind: str) -> None:
    """把 staging 烘焙成「换上去即可用」的状态。

    新解压的包里 .mcp.json 是 ``${VAR}`` 模板、agents/data-collector.md 是插件自带的旧版；
    若原样换上去，升级后的第一个会话会出现 MCP 注册失败 + data-collector 回退旧契约，要等
    下一次 bootstrap 才自愈。在交换前先烘焙，把这个已知降级窗口关掉。

    最佳努力：失败只提示，不影响交换（下次 bootstrap 仍会自愈）。
    """
    render = staging / "scripts" / "render_mcp_config.py"
    token_file = home / "token"
    if render.is_file() and gateway_url and token_file.is_file():
        try:
            proc = subprocess.run(
                [
                    sys.executable, str(render),
                    "--target", "plugin",
                    "--plugin-dir", str(staging),
                    "--gateway-url", gateway_url,
                    "--token-file", str(token_file),
                ],
                capture_output=True,
                timeout=30,
                env={**os.environ, "VANGOGH_HOME": str(home)},
            )
            if proc.returncode != 0:
                emit("预烘焙 MCP 配置失败，升级后首个会话可能需要 /vangogh:doctor --fix")
        except (OSError, subprocess.SubprocessError):
            emit("预烘焙 MCP 配置异常，升级后首个会话可能需要 /vangogh:doctor --fix")

    if kind != "claude":
        return
    dc_cache = home / "cache" / "system-agent-data-collector.md"
    if dc_cache.is_file():
        try:
            (staging / "agents").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dc_cache, staging / "agents" / "data-collector.md")
        except OSError:
            emit("预置 data-collector.md 失败，下次会话由 bootstrap 自愈")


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


def write_notice(home: Path, text: str) -> None:
    """留给 session-start.sh 消费：它会把这句话注入模型上下文，让 AI 主动告诉用户。

    这是整条链路的重点——原本的 stderr 提示用户根本看不见。
    """
    cache = home / "cache"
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
    """下载 + 校验 + 解压 + 预烘焙 + 打 ready 标记。返回是否准备好了新版本。"""
    home, plugin_dir, spec, kind = ctx["home"], ctx["plugin_dir"], ctx["spec"], ctx["kind"]
    gateway_url = ctx["gateway_url"]

    if auto and not auto_update_enabled():
        return False
    if not gateway_url:
        if not auto:
            emit("未能解析网关地址（VANGOGH_GATEWAY_URL / ~/.vangogh/env），无法检查更新")
        return False

    local_ver = read_local_version(plugin_dir, spec["version_file"])
    if not local_ver:
        emit(f"读不到本地版本（{plugin_dir / spec['version_file']}），跳过更新")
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
        emit(f"已是最新（{local_ver}）")
        return False

    # 已经为同一版本准备好过 staging，就不重复下载（bootstrap 每次会话都会跑到这里）。
    ready = read_ready(home, kind)
    if ready and ready.get("version") == remote_ver and ready_path(ready) is not None:
        if auto:
            emit(f"新版本 {remote_ver} 已就绪，下次会话启动时自动生效")
        return True

    emit(f"发现新版本 {local_ver} → {remote_ver}，开始下载")
    tar_url = f"{gateway_url}/download/{spec['download_path']}/{spec['tar_name']}"
    payload = http_get(tar_url, DOWNLOAD_TIMEOUT)
    if not payload:
        emit(f"下载失败：{tar_url}")
        return False

    root = staging_root(home)
    staging = root / f"{kind}-{remote_ver}"
    rmtree_quiet(staging)
    tmp_tar = Path(tempfile.mkstemp(prefix=f"{kind}-", suffix=".tar.gz", dir=str(root))[1])
    try:
        tmp_tar.write_bytes(payload)
        expected_sha = str(meta.get("sha256") or "")
        if expected_sha:
            actual = sha256_file(tmp_tar)
            if actual != expected_sha:
                emit(f"下载物校验失败（sha256 不符），放弃本次更新：{actual[:12]}… != {expected_sha[:12]}…")
                return False
        else:
            emit("服务端未提供 sha256，跳过完整性校验")
        if not extract_tar(tmp_tar, staging):
            rmtree_quiet(staging)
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
        return False

    prebake(staging, home, gateway_url, kind)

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
    """把 ready 的 staging 换成正式目录。"""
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

    # 交换前再验一次：staging 可能被 .staging 的 7 天孤儿回收动过，或上次预烘焙半途失败。
    missing = check_required(staging, spec["required"])
    if missing:
        emit(f"待生效包不完整（缺 {missing}），已丢弃")
        rmtree_quiet(staging)
        try:
            ready_marker(home, kind).unlink()
        except OSError:
            pass
        return False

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
        f"vangogh 插件已自动更新（{label}）。新的命令 / 技能 / hook 需要**完全重启客户端**后才生效。",
    )
    return True


def do_check(ctx: dict[str, Any]) -> int:
    home, plugin_dir, spec, kind = ctx["home"], ctx["plugin_dir"], ctx["spec"], ctx["kind"]
    gateway_url = ctx["gateway_url"]
    local_ver = read_local_version(plugin_dir, spec["version_file"]) or "未知"
    emit(f"本地版本：{local_ver}（{plugin_dir}）")
    if not auto_update_enabled():
        emit("自动更新已关闭（VANGOGH_AUTO_UPDATE=0）；/vangogh:update 仍可手动更新")
    if not gateway_url:
        emit("未能解析网关地址，无法查询服务端版本")
        return 1
    meta = fetch_remote_meta(gateway_url, spec["download_path"])
    if not meta:
        emit("网关不可达或无版本文件")
        return 1
    remote_ver = str(meta.get("version") or "未知")
    emit(f"服务端版本：{remote_ver}（构建于 {meta.get('built_at', '未知')}）")
    ready = read_ready(home, kind)
    if ready:
        emit(f"待生效：{ready.get('version')}（下次会话启动时自动换上，或现在执行 /vangogh:update）")
    if remote_ver == local_ver:
        emit("结论：已是最新")
    else:
        emit("结论：有新版本，执行 /vangogh:update 立即更新")
    return 0


def do_rollback(ctx: dict[str, Any]) -> int:
    plugin_dir = ctx["plugin_dir"]
    prev = plugin_dir.parent / f"{plugin_dir.name}.prev"
    if not prev.is_dir():
        emit(f"没有可回滚的上一版本（{prev} 不存在）")
        return 1
    trash = plugin_dir.parent / f"{plugin_dir.name}.rollback-tmp"
    rmtree_quiet(trash)
    try:
        os.rename(plugin_dir, trash)
        os.rename(prev, plugin_dir)
    except OSError as exc:
        emit(f"回滚失败：{exc}")
        return 1
    rmtree_quiet(trash)
    ver = read_local_version(plugin_dir, ctx["spec"]["version_file"]) or "未知"
    emit(f"已回滚到上一版本（{ver}），请完全重启客户端生效")
    write_notice(ctx["home"], f"vangogh 插件已回滚到 {ver}，需完全重启客户端后生效。")
    return 0


def build_context(args: argparse.Namespace) -> dict[str, Any]:
    home = Path(args.vangogh_home) if args.vangogh_home else vangogh_home()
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
        "gateway_url": resolve_gateway_url(args.gateway_url, home),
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
    action.add_argument("--prepare", action="store_true", help="下载并准备新版本（自动路径）")
    action.add_argument("--apply-if-ready", action="store_true", help="有待生效包则原子交换（自动路径）")
    action.add_argument("--now", action="store_true", help="立即检查 + 下载 + 生效（手动路径）")
    action.add_argument("--rollback", action="store_true", help="回滚到上一版本")
    args = parser.parse_args(argv)

    ctx = build_context(args)
    plugin_dir = ctx["plugin_dir"]

    if args.rollback:
        return do_rollback(ctx)
    if args.check:
        return do_check(ctx)

    if not plugin_dir.is_dir():
        emit(f"插件目录不存在：{plugin_dir}，跳过更新")
        return 0

    if args.prepare:
        do_prepare(args, ctx, auto=True)
        return 0
    if args.apply_if_ready:
        do_apply(ctx, auto=True)
        return 0

    # --now：手动路径，不受 VANGOGH_AUTO_UPDATE 开关限制。
    if do_prepare(args, ctx, auto=False):
        if do_apply(ctx, auto=False):
            emit("请完全重启客户端后生效。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
