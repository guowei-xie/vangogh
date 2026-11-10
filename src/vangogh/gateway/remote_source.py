"""远程 SQL-over-HTTP 数据源执行器。

与 common/lark_client.py 同风格：httpx 手写、每次请求独立 AsyncClient、超时从
配置取、上游错误统一翻译成可枚举 VangoghError（对照 business_db._translate_duckdb_error
的模式，绝不让远端异常兜成 INTERNAL_ERROR）。

远端契约（见 docs/remote-source-protocol.md）：
- POST {base_url}/query  body {"sql": "<单条 SELECT>"} →
  {columns, rows, row_count, elapsed_ms, auto_limit_applied, auto_limit_truncated,
   effective_limit, meta:{as_of, run_id, stale_months, caveats}}
- GET  {base_url}/me | /tables | /tables/{name}（admin 健康检查与元数据同步用）
- 错误体 {"error":{code,message,details},"request_id"}；错误码是远端的稳定契约。

**不做自动重试**：POST /query 成本高且调用方（agent/运营）本就有重试心智；
429 带 Retry-After 应由上层退避，网关内卷积压只会放大远端压力。

序列化口径提醒（原样透传，不在本层转换）：远端 DECIMAL → 字符串（保 4 位小数）、
date/datetime → ISO 字符串。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx

from vangogh.common.config import DataSourceCfg, get_config
from vangogh.common.errors import (
    BackendSqlError,
    DataNotReady,
    DataSourceAuthFailed,
    DataSourceUnavailable,
    VangoghError,
    QueryTimeout,
    RateLimited,
    RemoteQueryRejected,
)

# 远端稳定错误码 → 本地错误类的分组。不在任何组里的未知码走 DataSourceUnavailable
# （远端契约演进出新码时 fail-closed，宁可 503 也不误标成 SQL 问题）。
_AUTH_CODES = {"API_KEY_INVALID", "DATA_APP_DISABLED"}
_REJECTED_CODES = {
    "SQL_PARSE_FAILED",
    "FORBIDDEN_STMT",
    "FORBIDDEN_FUNC",
    "FORBIDDEN_TABLE",
    "FORBIDDEN_COLUMN",
}


@dataclass(frozen=True)
class RemoteResult:
    """一次远程查询的完整返回。

    刻意不与 business_db.execute_select 的裸 (cols, rows) 同签名——远程多出
    新鲜度 meta、request_id 与远端 LIMIT 信息，硬凑同签名会丢信息。
    只保留路由层实际消费的字段：远端的 row_count 由 len(rows) 可推导、
    auto_limit_applied 按设计取本地口径，均不解析。
    """

    columns: list[str]
    rows: list[list[Any]]
    remote_elapsed_ms: int
    auto_limit_truncated: bool
    effective_limit: int | None
    # {as_of, run_id, stale_months, caveats}；远端未附带时为 None。
    # 字段名属远端 wire 契约，只在下面两个视图方法里解析——调用方不要直接 .get()。
    meta: dict[str, Any] | None
    request_id: str | None

    def response_meta(self, source_code: str) -> dict[str, Any]:
        """查询响应里 source_meta 键的形状（给调用方/agent 的新鲜度视图）。"""
        m = self.meta or {}
        return {
            "source": source_code,
            "as_of": m.get("as_of"),
            "stale_months": m.get("stale_months") or [],
            "caveats": m.get("caveats") or [],
            "request_id": self.request_id,
            "remote_elapsed_ms": self.remote_elapsed_ms,
        }

    def audit_meta(self, source_code: str) -> dict[str, Any]:
        """审计 details.data_source 的瘦视图：留可对账锚点，不记 caveats 长文本。"""
        m = self.meta or {}
        return {
            "source_code": source_code,
            "remote_request_id": self.request_id,
            "remote_elapsed_ms": self.remote_elapsed_ms,
            "as_of": m.get("as_of"),
            "stale_months": m.get("stale_months") or [],
        }


def _source_cfg(source_code: str) -> DataSourceCfg:
    """取数据源配置；未配置/未启用/base_url 缺失一律 fail-closed。"""
    cfg = get_config().data_sources.get(source_code)
    if cfg is None:
        raise DataSourceUnavailable(
            source_code, "config.ini 中没有对应的 [data_source] 段"
        )
    if not cfg.enabled:
        raise DataSourceUnavailable(source_code, "数据源已在 config.ini 中禁用")
    if not cfg.base_url:
        raise DataSourceUnavailable(source_code, "base_url 未配置")
    return cfg


def _auth_headers(source_code: str, cfg: DataSourceCfg) -> dict[str, str]:
    try:
        key = cfg.resolve_api_key()
    except FileNotFoundError as e:
        raise DataSourceUnavailable(source_code, str(e)) from e
    if not key:
        raise DataSourceUnavailable(source_code, "api_key 未配置")
    return {"Authorization": f"Bearer {key}"}


def _parse_retry_after(value: str | None) -> int:
    try:
        return max(1, int(float(value))) if value else 1
    except ValueError:
        return 1


def _translate_remote_error(
    source_code: str,
    status: int,
    body: dict[str, Any] | None,
    retry_after: str | None = None,
) -> VangoghError:
    """远端 HTTP 错误 → 可枚举 VangoghError（映射表见模块 docstring 与 PRD §9.2）。

    wire → error 的翻译只有这一个入口（含 Retry-After 头），出口统一带
    data_source_key（DataSource* 系错误类在 __init__ 里自带，其余在此补）。
    """
    err = (body or {}).get("error") or {}
    remote_code = err.get("code") or ""
    remote_message = err.get("message") or ""
    request_id = (body or {}).get("request_id")

    e: VangoghError
    if remote_code in _AUTH_CODES:
        e = DataSourceAuthFailed(source_code, remote_code)
    elif remote_code in _REJECTED_CODES:
        e = RemoteQueryRejected(source_code, remote_code, remote_message, request_id)
    elif remote_code == "BACKEND_SQL_ERROR":
        e = BackendSqlError(remote_message)
    elif remote_code == "RATE_LIMITED":
        e = RateLimited(retry_after=_parse_retry_after(retry_after))
    elif remote_code == "DATA_NOT_READY":
        e = DataNotReady(source_code, remote_message)
    elif remote_code == "QUERY_TIMEOUT":
        e = QueryTimeout()
    elif status == 404 and not remote_code:
        # 远端关闸时路由不挂载，返回裸 404（无错误体）
        e = DataSourceUnavailable(
            source_code, "远端返回 404，data-api 可能未开闸或 base_url 配错"
        )
    else:
        e = DataSourceUnavailable(
            source_code,
            f"远端返回不可识别的错误 (http={status}, code={remote_code or '无'})",
        )
    e.data_source_key = f"http.{source_code}"
    return e


async def _request(
    source_code: str,
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """发一次请求并返回解析后的 JSON；错误统一翻译。

    响应体大小双重防护：先看 content-length 头，再流式累计（远端不给头或谎报
    时兜底），超限抛 DataSourceUnavailable 提示收窄查询。
    """
    cfg = _source_cfg(source_code)
    headers = _auth_headers(source_code, cfg)
    url = f"{cfg.base_url.rstrip('/')}{path}"
    max_bytes = cfg.max_response_mb * 1024 * 1024
    try:
        async with httpx.AsyncClient(timeout=cfg.timeout_sec) as client:
            async with client.stream(
                method, url, headers=headers, json=json_body
            ) as resp:
                declared = resp.headers.get("content-length")
                if declared and int(declared) > max_bytes:
                    raise DataSourceUnavailable(
                        source_code,
                        f"响应体超过 {cfg.max_response_mb}MB 上限，请收窄查询范围",
                    )
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise DataSourceUnavailable(
                            source_code,
                            f"响应体超过 {cfg.max_response_mb}MB 上限，请收窄查询范围",
                        )
                status = resp.status_code
                retry_after = resp.headers.get("Retry-After")
    except VangoghError:
        raise
    except httpx.HTTPError as e:
        raise DataSourceUnavailable(
            source_code, f"网络请求失败: {type(e).__name__}: {e}"
        ) from e

    try:
        body = json.loads(buf) if buf else None
    except ValueError:
        body = None
    if status >= 400:
        raise _translate_remote_error(
            source_code, status, body if isinstance(body, dict) else None, retry_after
        )
    if not isinstance(body, dict):
        raise DataSourceUnavailable(
            source_code, "远端返回了不可解析的响应（非 JSON 对象）"
        )
    return body


async def execute_remote_select(source_code: str, sql: str) -> RemoteResult:
    """执行单条 SELECT。SQL 必须已通过本地 sql_guard 校验（ACL/LIMIT 均已注入）。"""
    body = await _request(source_code, "POST", "/query", json_body={"sql": sql})
    return RemoteResult(
        columns=body.get("columns") or [],
        rows=body.get("rows") or [],
        remote_elapsed_ms=int(body.get("elapsed_ms") or 0),
        auto_limit_truncated=bool(body.get("auto_limit_truncated")),
        effective_limit=body.get("effective_limit"),
        meta=body.get("meta"),
        request_id=body.get("request_id"),
    )


async def fetch_me(source_code: str) -> dict[str, Any]:
    """远端 /me：应用信息、可查表、生效限流与查询限制（admin 健康检查用）。"""
    return await _request(source_code, "GET", "/me")


async def fetch_remote_tables(source_code: str) -> list[dict[str, Any]]:
    """远端 /tables：可查表清单（含描述/行数）。"""
    body = await _request(source_code, "GET", "/tables")
    return body.get("tables") or []


async def fetch_remote_table_schema(source_code: str, table: str) -> dict[str, Any]:
    """远端 /tables/{name}：单表字段字典（同步进 TablesMeta 的数据来源）。"""
    return await _request(source_code, "GET", f"/tables/{table}")
