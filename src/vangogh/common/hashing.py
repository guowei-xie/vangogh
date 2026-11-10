"""共用 SHA-256 与 canonical JSON 工具。

仓内三种哈希用途共用一套底层实现，避免规则漂移：
- 内容资产 `content_hash`：裸 hex（``sha256_hex``）
- `role_pack_versions.checksum` / `system_agents.checksum`：``sha256:<hex>`` 前缀
- gateway `audit_log.payload_hash`：裸 hex
"""
from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(value: Any) -> str:
    """对 dict / list / scalar 做"字段顺序无关、Unicode 直出"的序列化。

    list 顺序敏感（保留语义）；dict 按 key 排序；datetime 等非原生类型走 ``str(...)``。
    """
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def sha256_hex(data: str | bytes) -> str:
    """裸 SHA-256 十六进制；用于 content_hash / payload_hash。"""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def sha256_tagged(data: str | bytes) -> str:
    """带 ``sha256:`` 前缀的 SHA-256；用于 role_pack / system_agent checksum。"""
    return "sha256:" + sha256_hex(data)
