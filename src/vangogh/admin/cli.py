"""`vangogh-admin` 命令行入口。

- 不带参数 / `serve`：启动后台服务（与历史行为一致）。
- `create-superuser`：建（或把已有账号提升为）本地超管，解决首个管理员的冷启动。

密码来源优先级：--password > 环境变量 VANGOGH_ADMIN_PASSWORD > 交互输入（两次确认）。
非交互环境（CI / docker）用环境变量，避免密码进 shell history / 进程列表。
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

from sqlalchemy import select

_PASSWORD_ENV = "VANGOGH_ADMIN_PASSWORD"


def _read_password(cli_value: str | None) -> str:
    if cli_value:
        return cli_value
    env = os.environ.get(_PASSWORD_ENV)
    if env:
        return env
    if not sys.stdin.isatty():
        raise SystemExit(f"未提供密码：请用 --password 或环境变量 {_PASSWORD_ENV}")
    first = getpass.getpass("Password: ")
    second = getpass.getpass("Password (again): ")
    if first != second:
        raise SystemExit("两次输入的密码不一致")
    return first


async def create_superuser(
    username: str, password: str, display_name: str | None, *, update_existing: bool
) -> str:
    """建本地超管；账号已存在时 update_existing=True 则重置其密码并提升为超管。返回结果说明。"""
    from vangogh.common.db import get_engine
    from vangogh.common.passwords import validate_password_policy

    try:
        validate_password_policy(password)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    try:
        return await _create_superuser(
            username, password, display_name, update_existing=update_existing
        )
    finally:
        await get_engine().dispose()


async def _create_superuser(
    username: str, password: str, display_name: str | None, *, update_existing: bool
) -> str:
    from vangogh.admin.services import admin_user_svc
    from vangogh.common.db import get_session_factory
    from vangogh.common.models import AdminUser
    from vangogh.common.passwords import hash_password

    async with get_session_factory()() as session:
        existing = (
            await session.execute(select(AdminUser).where(AdminUser.username == username))
        ).scalar_one_or_none()
        if existing is not None:
            if not update_existing:
                raise SystemExit(
                    f"账号 {username} 已存在；如需重置其密码并设为超管，加 --update-existing"
                )
            existing.password_hash = hash_password(password)
            existing.is_super = 1
            existing.status = "active"
            await session.commit()
            return f"已更新账号 {username}：重置密码并设为超管"
        await admin_user_svc.create_local_user(
            session,
            username=username,
            password=password,
            display_name=display_name,
            is_super=True,
            operator="cli",
        )
        return f"已创建超管账号 {username}"


def _serve() -> None:
    from vangogh.admin.server import run

    run()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="vangogh-admin", description="vangogh 运营后台")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="启动后台服务（默认）")
    p = sub.add_parser("create-superuser", help="创建本地超级管理员账号")
    p.add_argument("--username", required=True)
    p.add_argument("--password", default=None, help=f"不传则读 {_PASSWORD_ENV} 或交互输入")
    p.add_argument("--display-name", default=None)
    p.add_argument(
        "--update-existing",
        action="store_true",
        help="账号已存在时重置其密码并设为超管（默认报错退出）",
    )
    args = parser.parse_args(argv)

    if args.cmd in (None, "serve"):
        _serve()
        return
    if args.cmd == "create-superuser":
        from vangogh.common.errors import VangoghError

        password = _read_password(args.password)
        try:
            msg = asyncio.run(
                create_superuser(
                    args.username,
                    password,
                    args.display_name,
                    update_existing=args.update_existing,
                )
            )
        except VangoghError as e:
            raise SystemExit(f"{e.code}: {e.message}") from None
        print(msg)


if __name__ == "__main__":
    main()
