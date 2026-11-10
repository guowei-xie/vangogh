#!/usr/bin/env python3
"""盘点 in-flight ChangeProposal 中含未识别字段的 payload。

背景：`validate_asset_payload` 已加未知字段拒绝（CP_PAYLOAD_UNKNOWN_FIELD）。
上线前必须扫一遍 status ∈ (draft, proposed) 的提案池——若历史 payload 含
typo 或废弃字段，apply 时会从原"merged ok"变 422。结果非零行必须由运营
逐条 reject 或推清洁 revision 清零，是发版门禁。

只读，不修库。跳过 role_pack_version / role_pack_meta（已被 Pydantic
extra="forbid" 保护）。

用法：
    VANGOGH_CONFIG=deploy/config/config.dev.secret.ini \\
        uv run python scripts/audit_proposal_payload_unknown_fields.py \\
        [--out /tmp/audit.tsv]
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.asset_validation import ASSET_ALLOWED_FIELDS
from vangogh.common.db import get_engine, get_session_factory
from vangogh.common.models import ChangeProposal, ChangeProposalRevision

# 已被 Pydantic extra="forbid" 保护，无需盘点。
_SKIP_KINDS = {"role_pack_version", "role_pack_meta"}

_HEADER = (
    "scope",
    "proposal_id",
    "revision_id",
    "target_kind",
    "target_code",
    "status",
    "unknown_fields",
)


def _unknown(target_kind: str, payload: object) -> list[str]:
    if target_kind in _SKIP_KINDS:
        return []
    if not isinstance(payload, dict):
        return []
    allowed = ASSET_ALLOWED_FIELDS.get(target_kind)
    if allowed is None:
        # 未在 ASSET_ALLOWED_FIELDS 表里的 kind（例如未来新加），保守上报全部 keys
        # 让运营人工判断；不静默放过。
        return sorted(payload.keys())
    return sorted(k for k in payload if k not in allowed)


async def _scan(session: AsyncSession, out: TextIO) -> int:
    out.write("\t".join(_HEADER) + "\n")
    hit = 0

    proposals = (
        await session.execute(
            select(ChangeProposal).where(
                ChangeProposal.status.in_(("draft", "proposed"))
            )
        )
    ).scalars().all()

    for p in proposals:
        base_unknown = _unknown(p.target_kind, p.base_payload)
        if base_unknown:
            hit += 1
            out.write(
                "\t".join(
                    [
                        "base",
                        str(p.id),
                        "",
                        p.target_kind,
                        p.target_code,
                        p.status,
                        ",".join(base_unknown),
                    ]
                )
                + "\n"
            )

    if not proposals:
        return 0

    proposal_ids = [p.id for p in proposals]
    kind_by_proposal = {p.id: p.target_kind for p in proposals}
    code_by_proposal = {p.id: p.target_code for p in proposals}
    status_by_proposal = {p.id: p.status for p in proposals}

    revisions = (
        await session.execute(
            select(ChangeProposalRevision).where(
                ChangeProposalRevision.proposal_id.in_(proposal_ids)
            )
        )
    ).scalars().all()

    for r in revisions:
        target_kind = kind_by_proposal[r.proposal_id]
        rev_unknown = _unknown(target_kind, r.payload)
        if rev_unknown:
            hit += 1
            out.write(
                "\t".join(
                    [
                        "revision",
                        str(r.proposal_id),
                        str(r.id),
                        target_kind,
                        code_by_proposal[r.proposal_id],
                        status_by_proposal[r.proposal_id],
                        ",".join(rev_unknown),
                    ]
                )
                + "\n"
            )

    return hit


async def _main(out_path: str | None) -> int:
    # 先取引擎再进 try，收尾时必须在事件循环还活着的时候关掉连接池：``async with``
    # 只把连接还回池子，池里的 aiomysql Connection 要等循环关闭后才被 GC，它的
    # __del__ 去调 loop.call_soon() 会打出一串 "Exception ignored in ...
    # RuntimeError: Event loop is closed"。与其它一次性脚本（seed_globals /
    # 其他运维脚本）保持同一收尾方式。
    engine = get_engine()
    try:
        factory = get_session_factory()
        async with factory() as session:
            if out_path:
                with open(out_path, "w", encoding="utf-8") as fh:
                    hit = await _scan(session, fh)
                print(f"[audit] 写入 {out_path}，命中 {hit} 行", file=sys.stderr)
            else:
                hit = await _scan(session, sys.stdout)
                print(f"[audit] 命中 {hit} 行", file=sys.stderr)
    finally:
        await engine.dispose()
    return 0 if hit == 0 else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="盘点 in-flight ChangeProposal 中含未识别字段的 payload（只读）。"
    )
    parser.add_argument(
        "--out",
        default=None,
        help="TSV 输出路径；未指定时打到 stdout。",
    )
    args = parser.parse_args()
    rc = asyncio.run(_main(args.out))
    sys.exit(rc)


if __name__ == "__main__":
    main()
