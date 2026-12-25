#!/usr/bin/env python3
"""Seed 平台全局资产：data-collector agent + 平台全局 system_prompt。

只覆盖跨角色统一的「全局」资产；角色包及其内容（指标 / 方法 / SQL 模板 / workflow /
角色 system_prompt / 表元数据）不在此脚本范围，统一走 admin UI 与 ChangeProposal 提案流。

重复运行幂等：同名 active 已存在且 checksum 一致直接跳过；checksum 不同时打印提示但
不覆盖（避免脚本静默覆盖运营在后台已发布的更新），需要更新走 admin 后台发版本。

用法：
    VANGOGH_CONFIG=deploy/config/config.dev.secret.ini uv run python scripts/seed_globals.py
"""
from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vangogh.admin.services import content_svc
from vangogh.admin.services.role_pack_svc import GLOBAL_SYSTEM_PROMPT_CODE
from vangogh.admin.templates import (
    load_data_collector_agent_md,
    load_platform_global_system_prompt_md,
)
from vangogh.common.config import get_config
from vangogh.common.db import get_engine
from vangogh.common.models import SystemAgent, SystemPromptDef


def _checksum(content: str) -> str:
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


async def _seed_data_collector_agent(session: AsyncSession) -> None:
    content = load_data_collector_agent_md()
    checksum = _checksum(content)

    existing = (
        await session.execute(
            select(SystemAgent).where(
                SystemAgent.name == "data-collector",
                SystemAgent.status == "active",
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        if existing.checksum == checksum:
            print(f"[skip] data-collector active 已存在且内容一致（{existing.version}）")
            return
        print(
            f"[note] data-collector active 已存在但内容不同：{existing.version} "
            f"(checksum={existing.checksum[:16]}…)；本脚本不覆盖，请通过 admin API 发布新版本"
        )
        return

    row = SystemAgent(
        name="data-collector",
        version="0.2.0",
        content_md=content,
        checksum=checksum,
        status="active",
        change_summary=(
            "初始基线版本：v0.1.0。包含前情提要（session_scenario / expected_outcome）、"
            "skill_meta → ops_notes 路由、客户端覆盖契约、数据分析团队措辞、staging 严格清理。"
        ),
        updated_by="seed",
    )
    session.add(row)
    await session.commit()
    print(f"[ok] data-collector v0.1.0 active 已写入（checksum={checksum[:16]}…）")


async def _seed_platform_global_system_prompt(session: AsyncSession) -> None:
    content = load_platform_global_system_prompt_md()
    name = "平台全局 · 对外术语规范"

    existing = (
        await session.execute(
            select(SystemPromptDef).where(
                SystemPromptDef.code == GLOBAL_SYSTEM_PROMPT_CODE,
            )
        )
    ).scalar_one_or_none()

    content_hash = content_svc.compute_system_prompt_hash(name=name, content=content)

    if existing is not None:
        if existing.content_hash == content_hash and existing.enabled:
            print(
                f"[skip] {GLOBAL_SYSTEM_PROMPT_CODE} 已存在且内容一致（enabled=True）"
            )
            return
        print(
            f"[note] {GLOBAL_SYSTEM_PROMPT_CODE} 已存在但内容/状态不同 "
            f"(enabled={existing.enabled}, hash={existing.content_hash[:16]}…)；"
            "本脚本不覆盖，请通过 admin 后台或 propose 流程更新"
        )
        return

    session.add(
        SystemPromptDef(
            code=GLOBAL_SYSTEM_PROMPT_CODE,
            name=name,
            content=content,
            enabled=True,
            content_hash=content_hash,
        )
    )
    await session.commit()
    print(
        f"[ok] {GLOBAL_SYSTEM_PROMPT_CODE} 已写入（enabled=True, hash={content_hash[:16]}…）"
    )


async def main() -> None:
    get_config()
    engine = get_engine()
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as session:
        await _seed_data_collector_agent(session)
        await _seed_platform_global_system_prompt(session)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
