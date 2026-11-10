#!/usr/bin/env python3
"""本 skill 的自更新器：检查发布网关上有没有更新的 vangogh-operate 版本，并就地升级。

为什么需要它：本 skill 是独立发布物（`static/download/skill-vangogh-operate/`），装在
``~/.claude/skills/vangogh-operate``，既不属于任何插件、也没有 SessionStart hook——
运营同学装完之后，服务端再发多少版都不会有任何提示。于是由 SKILL.md 的「第零步」在每次
被触发时跑一次 ``--check``，用到才检查，不依赖任何常驻机制。

升级怎么做到不丢配置、不留垃圾：
- ``config.yaml``（含 admin PAT）在解压后**立刻**复制进 staging 并 chmod 600，交换完成即就位，
  中间没有「配置缺失」的窗口。
- staging 与备份都放在 ``~/.claude/`` 下的隐藏目录，**不能**放 ``~/.claude/skills/`` 里——
  那个目录会被 Claude Code 逐个当作 skill 扫描，留一份带 SKILL.md 的备份会变成重名技能。
- 目录 rename 是同文件系统内的原子操作；失败一律回滚到旧目录，绝不留半个装好的 skill。

用法：
  python3 scripts/self_update.py --check     # 只比对版本，不改任何文件
  python3 scripts/self_update.py --apply     # 下载 + 校验 + 就地升级（保留 config.yaml）

网关地址解析顺序：``--gateway-url`` > 包内 ``_release.json``（构建期烙入）> ``$VANGOGH_GATEWAY_URL``
> ``~/.vangogh/env``。运营机器往往从没装过客户端插件，所以包内 ``_release.json`` 是主路径。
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

SKILL_DIR = Path(__file__).resolve().parent.parent
DOWNLOAD_PATH = "skill-vangogh-operate"
TAR_NAME = "vangogh-operate-skill-latest.tar.gz"
USER_AGENT = "vangogh-operate-self-update/0.1.0"
REQUIRED = (
    "SKILL.md",
    "VERSION",
    "scripts/vangogh_admin.py",
    "assets/config.example.yaml",
)
# 升级要原样带过去的用户私有文件（不在发布包里）。
PRESERVE = ("config.yaml",)


def emit(msg: str) -> None:
    print(f"[operate-skill update] {msg}")


def normalize_gateway_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    return url


def gateway_from_env_file() -> str:
    env_path = Path(os.environ.get("VANGOGH_HOME") or (Path.home() / ".vangogh")) / "env"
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
        return value
    return ""


def gateway_from_release_json() -> str:
    try:
        data = json.loads((SKILL_DIR / "_release.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(data.get("gateway_url") or "") if isinstance(data, dict) else ""


def resolve_gateway_url(arg_url: str) -> str:
    for candidate in (
        arg_url,
        gateway_from_release_json(),
        os.environ.get("VANGOGH_GATEWAY_URL", ""),
        gateway_from_env_file(),
    ):
        norm = normalize_gateway_url(candidate)
        if norm:
            return norm
    return ""


def local_version() -> str:
    try:
        text = (SKILL_DIR / "VERSION").read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def http_get(url: str, timeout: int) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return resp.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return None


def remote_meta(gateway_url: str) -> dict | None:
    raw = http_get(f"{gateway_url}/download/{DOWNLOAD_PATH}/plugin-version.json", 8)
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def missing_required(root: Path) -> str:
    for rel in REQUIRED:
        if not (root / rel).exists():
            return rel
    return ""


def cmd_check(gateway_url: str) -> int:
    local = local_version() or "未知"
    emit(f"本地版本：{local}")
    if not gateway_url:
        emit("未能解析网关地址（包内 _release.json / $VANGOGH_GATEWAY_URL / ~/.vangogh/env 均无），跳过检查")
        return 1
    meta = remote_meta(gateway_url)
    if not meta:
        emit(f"网关不可达或无版本文件：{gateway_url}")
        return 1
    remote = str(meta.get("version") or "未知")
    emit(f"服务端版本：{remote}（构建于 {meta.get('built_at', '未知')}）")
    if remote == local:
        emit("结论：已是最新")
        return 0
    emit("结论：有新版本，执行 `python3 scripts/self_update.py --apply` 升级")
    return 0


def cmd_apply(gateway_url: str) -> int:
    local = local_version()
    if not gateway_url:
        emit("未能解析网关地址，无法升级")
        return 1
    meta = remote_meta(gateway_url)
    if not meta:
        emit(f"网关不可达或无版本文件：{gateway_url}")
        return 1
    remote = str(meta.get("version") or "")
    if not remote:
        emit("服务端版本文件格式异常，放弃升级")
        return 1
    if remote == local:
        emit(f"已是最新（{local}）")
        return 0

    emit(f"发现新版本 {local or '未知'} → {remote}，开始下载")
    payload = http_get(f"{gateway_url}/download/{DOWNLOAD_PATH}/{TAR_NAME}", 60)
    if not payload:
        emit("下载失败，保持当前版本不变")
        return 1
    expected = str(meta.get("sha256") or "")
    if expected:
        actual = sha256_bytes(payload)
        if actual != expected:
            emit(f"下载物校验失败（sha256 不符），放弃升级：{actual[:12]}… != {expected[:12]}…")
            return 1
    else:
        emit("服务端未提供 sha256，跳过完整性校验")

    # staging / 备份都放 ~/.claude 下的隐藏目录：skills/ 里的任何目录都会被当成一个技能扫描。
    base = SKILL_DIR.parent.parent
    staging = base / f".{SKILL_DIR.name}.staging"
    backup = base / f".{SKILL_DIR.name}.prev"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)

    tar_fd, tar_name = tempfile.mkstemp(prefix="operate-skill-", suffix=".tar.gz", dir=str(base))
    tar_path = Path(tar_name)
    try:
        with os.fdopen(tar_fd, "wb") as handle:
            handle.write(payload)
        proc = subprocess.run(
            ["tar", "-xzf", str(tar_path), "--strip-components=1", "-C", str(staging)],
            capture_output=True,
            timeout=120,
        )
        if proc.returncode != 0:
            emit(f"解压失败：{proc.stderr.decode('utf-8', 'replace').strip()}")
            shutil.rmtree(staging, ignore_errors=True)
            return 1
    except (OSError, subprocess.SubprocessError) as exc:
        emit(f"解压失败：{exc}")
        shutil.rmtree(staging, ignore_errors=True)
        return 1
    finally:
        try:
            tar_path.unlink()
        except OSError:
            pass

    missing = missing_required(staging)
    if missing:
        emit(f"归档不完整（缺 {missing}），放弃升级")
        shutil.rmtree(staging, ignore_errors=True)
        return 1

    # 配置先就位再交换：避免出现「新目录已生效但还没有 config.yaml」的窗口。
    for rel in PRESERVE:
        src = SKILL_DIR / rel
        if not src.is_file():
            continue
        dst = staging / rel
        try:
            shutil.copyfile(src, dst)
            os.chmod(dst, 0o600)
        except OSError as exc:
            emit(f"保留 {rel} 失败：{exc}，放弃升级（不能让你重新签发令牌）")
            shutil.rmtree(staging, ignore_errors=True)
            return 1

    shutil.rmtree(backup, ignore_errors=True)
    try:
        os.rename(SKILL_DIR, backup)
    except OSError as exc:
        emit(f"升级失败（旧目录不可重命名）：{exc}；当前版本未受影响")
        shutil.rmtree(staging, ignore_errors=True)
        return 1
    try:
        os.rename(staging, SKILL_DIR)
    except OSError as exc:
        emit(f"升级失败（新目录就位失败）：{exc}，正在回滚")
        try:
            os.rename(backup, SKILL_DIR)
            emit("已回滚到原版本")
        except OSError:
            emit(f"严重：回滚失败，旧目录暂在 {backup}，请手工改名回 {SKILL_DIR}")
        return 1

    shutil.rmtree(backup, ignore_errors=True)
    emit(f"已升级：{local or '未知'} → {remote}")
    emit("references/ 与 scripts/ 立即生效；SKILL.md 本体要等下一次会话重新加载。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="vangogh-operate skill 自更新")
    parser.add_argument("--gateway-url", default="", help="发布网关地址；缺省按包内 _release.json / 环境变量解析")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="只比对版本，不改任何文件")
    action.add_argument("--apply", action="store_true", help="下载并就地升级（保留 config.yaml）")
    args = parser.parse_args(argv)

    gateway_url = resolve_gateway_url(args.gateway_url)
    return cmd_check(gateway_url) if args.check else cmd_apply(gateway_url)


if __name__ == "__main__":
    raise SystemExit(main())
