# 远程数据源协议（SQL-over-HTTP）

> 除了本地业务库，vangogh 网关还能把查询转发给**远程 SQL 数据源**。只要一个 HTTP 服务实现了本文描述的 4 个接口，就可以作为数据源接入。
>
> 网关侧实现位于 `src/vangogh/gateway/remote_source.py`（执行器），后台侧位于 `src/vangogh/admin/services/remote_source_svc.py`（健康检查、结构对比、元数据同步）。本文与代码不一致时，以代码为准。

## 1. 接入方式

在网关和后台共用的配置文件中，为每个数据源写一段配置：

```ini
[data_source.example]          # code = example，作为 tables_meta.source_code
enabled = true
base_url = https://<remote-host>/data-api/v1   # 含 API 前缀，不带尾斜杠
api_key = <key>                # 或 api_key_file = /path/to/key（二选一，文件需 chmod 600）
timeout_sec = 40               # 网关侧整体超时，建议略大于远端自身的查询超时
max_response_mb = 64           # 响应体上限
auto_sync_interval_min = 60    # admin 定期重同步已登记表结构的周期（分钟，0 = 关闭）
```

关于这段配置：

- **配置文件是唯一的真源**。后台只读展示数据源，不提供修改入口。
- 下面任何一种情况，引用该源的查询都会直接返回 `DATA_SOURCE_UNAVAILABLE`，**绝不会回落到本地库**：
  - 这一段不存在；
  - `enabled = false`；
  - 缺少 `base_url`；
  - 拿不到 key；
  - 配置了 `api_key_file`，但文件不存在。

接入后，运营在后台「远程数据源」页把远端表**同步**进表元数据。此后这些远程表和本地表共用同一套角色包 ACL、模板列白名单和脱敏体系。

## 2. 通用约定

| 项 | 约定 |
|---|---|
| 鉴权 | 每个请求都带 `Authorization: Bearer <api_key>` |
| 编码 | 请求和响应都是 JSON（UTF-8） |
| SQL 方言 | 默认 **DuckDB 方言**，可用 `[data_source.<code>] dialect` 声明为其他 sqlglot 方言，必须与远端真实方言一致。网关在本地做完 ACL 校验和受限表重写后再转发，转发出去的 SQL 可能带有 `SELECT * EXCLUDE (...)` 子查询和已注入的 `LIMIT` |
| 序列化 | 网关原样透传，不做转换。建议远端把 DECIMAL 序列化为字符串，把日期和时间序列化为 ISO 字符串 |
| 重试 | 网关**不会自动重试**。429 由上层按 `Retry-After` 退避 |
| 响应体大小 | 网关先看 `Content-Length`，再在流式读取时累计字节数，超过 `max_response_mb` 即判失败 |

## 3. 接口

### 3.1 `POST {base_url}/query`

执行一条 SELECT。请求体：

```json
{"sql": "SELECT channel_code, SUM(pay_amount) AS gmv FROM remote_orders GROUP BY 1 LIMIT 1000"}
```

成功时返回 200：

```json
{
  "columns": ["channel_code", "gmv"],
  "rows": [["ch_app", "123456.7800"], ["ch_mini", "98765.4300"]],
  "row_count": 2,
  "elapsed_ms": 85,
  "auto_limit_applied": false,
  "auto_limit_truncated": false,
  "effective_limit": 1000,
  "meta": {
    "as_of": "2026-11-09",
    "run_id": "run_20261109_01",
    "stale_months": [],
    "caveats": ["11 月数据为月中快照"]
  },
  "request_id": "req_abc123"
}
```

各字段的用途：

- **网关会读取的字段**：
  - `columns`、`rows`；
  - `elapsed_ms`：记为 `remote_elapsed_ms`；
  - `auto_limit_truncated`、`effective_limit`；
  - `meta`：可选；
  - `request_id`：可选。
- **`row_count` 和 `auto_limit_applied`**：网关按本地口径自行计算，可以不返回。
- **`meta` 的去向**：网关会把它整理成查询响应里的 `source_meta`，返回给调用方（agent）：

  ```json
  {"source": "example", "as_of": "...", "stale_months": [...], "caveats": [...],
   "request_id": "...", "remote_elapsed_ms": 85}
  ```

  `stale_months` 不为空时，表示这些月份的数据可能还会变动，调用方应该带着保留看待相关数字。
- **审计**：审计记录只保留可以对账的锚点，即 `source_code`、`remote_request_id`、`as_of`、`stale_months`，不记录 caveats 的长文本。

### 3.2 `GET {base_url}/me`

后台用这个接口做健康检查。它应返回当前凭证对应的应用信息、可查的表、生效的限流和查询限制。网关不解析具体字段，只在后台原样展示，所以结构由远端自己决定。示例：

```json
{"app_code": "vangogh", "tables": ["remote_orders"], "rate_limit": {"per_second": 5}, "limits": {"max_rows": 10000}}
```

### 3.3 `GET {base_url}/tables`

返回当前凭证可以查的表：

```json
{"tables": [
  {"name": "remote_orders", "description": "远端订单宽表", "row_count": 1234567}
]}
```

`name` 必填，`description` 和 `row_count` 可选，用于后台展示。

### 3.4 `GET {base_url}/tables/{name}`

返回单张表的字段字典，这是写入表元数据的数据来源：

```json
{
  "name": "remote_orders",
  "description": "远端订单宽表",
  "columns": [
    {"name": "order_id", "type": "VARCHAR", "label": "订单号", "description": "主键"},
    {"name": "c_1", "type": "DECIMAL(18,4)", "label": "物流成本", "description": "动态成本列"}
  ]
}
```

每一列会按下表映射到 `tables_meta.columns_json`：

| 远端字段 | 本地字段 | 说明 |
|---|---|---|
| `name` | `name` | 必填 |
| `type` | `type` | |
| `label` | `cn_name` | 每次同步都以远端为准覆盖 |
| `description` | `semantic`（口径） | 每次同步都以远端为准覆盖 |
| — | `masked` | **本地治理标记**，远端没有这个概念，重同步时保留本地原值 |

列上出现其他额外的键（例如 `cost_side`）时，会作为附加信息原样保存。表的 `sensitivity` 同样以本地设置为准。

如果远端已经列出了这张表，但底表还没有建好，请返回错误码 `DATA_NOT_READY`（见 §4）。后台对比时会把它标成 `not_ready` 并跳过，不影响其他表。

## 4. 错误约定

出错时返回非 2xx 状态码，响应体格式如下：

```json
{"error": {"code": "FORBIDDEN_TABLE", "message": "表 x 不在授权范围", "details": {}}, "request_id": "req_abc123"}
```

**远端错误码是稳定契约**。网关按下表把它们翻译成本地错误，翻译后的错误都带 `data_source_key = "http.<code>"`：

| 远端 code / 情形 | 网关错误 | HTTP |
|---|---|---|
| `API_KEY_INVALID`、`DATA_APP_DISABLED` | `DATA_SOURCE_AUTH_FAILED`（远端拒绝了本平台的凭证，需要管理员处置） | 502 |
| `SQL_PARSE_FAILED`、`FORBIDDEN_STMT`、`FORBIDDEN_FUNC`、`FORBIDDEN_TABLE`、`FORBIDDEN_COLUMN` | `REMOTE_QUERY_REJECTED`（`details.remote_code` 中给出远端的错误码） | 400 |
| `BACKEND_SQL_ERROR` | `BACKEND_SQL_ERROR` | 400 |
| `RATE_LIMITED` | `RATE_LIMITED`（透传 `Retry-After` 响应头） | 429 |
| `QUERY_TIMEOUT` | `QUERY_TIMEOUT` | 504 |
| `DATA_NOT_READY` | `DATA_NOT_READY` | 503 |
| 404 且没有错误体（远端没开闸或 `base_url` 写错） | `DATA_SOURCE_UNAVAILABLE` | 503 |
| 网络错误、非 JSON 响应、未知错误码、响应体超限 | `DATA_SOURCE_UNAVAILABLE` | 503 |

远端如果演进出新的错误码，网关会按 `DATA_SOURCE_UNAVAILABLE` 处理（fail-closed），不会误报为 SQL 问题。

## 5. 路由与安全语义

- **按表路由**：SQL 通过本地 `validate_sql` 后，网关根据所引用表的 `tables_meta.source_code` 决定发往哪里：
  - 全部是本地表（`source_code` 为 NULL）→ 本地业务库；
  - 全部属于同一个远程源 → 整条 SQL 转发到该源的 `/query`；
  - 同时引用了多个数据源 → `CROSS_SOURCE_JOIN`（400），需要拆成两次查询。
- **防护不减层**：
  - 本地的 AST 白名单、表/列 ACL、行过滤、强制 LIMIT 照常**先**执行；
  - 远端自己的防护是第二道闸；
  - 脱敏仍按本地的 `columns_json[].masked` 在网关侧执行。
- **探活不消耗配额**：`check_role_reachability` 对远程表只校验配置是否可用，不会向远端发请求。
- **同名防御**：`tables_meta` 以裸表名为主键，一张表只能属于一个来源。同步时如果遇到同名、但来源不同的表（包括本地表），会跳过并报告为 conflict，绝不覆盖。

## 6. 结构同步与动态列

后台「远程数据源」页提供三个操作：

1. **健康检查**：调用 `/me`。
2. **结构对比**：调用一次 `/tables`，再对每张表调用 `/tables/{name}`。逐表给出以下状态之一：
   - `new`：远端有、本地没有；
   - `synced`：已同步；
   - `drifted`：列有增删，附带 `columns_added` / `columns_removed`；
   - `conflict`：与其他来源的表同名；
   - `not_ready`：远端底表还没建好；
   - `archived`：本地已下线，不再同步。

   本地登记为本源、但远端已经查不到的表，会单独列为 `local_only`，表示远端可能下架或改名了，交由运营人工下线。
3. **同步**：把选中的表 upsert 进 `tables_meta`。

**动态列**（例如远端按类别生成的 `c_1`、`c_2`、…`c_N`）：远端新增列以后，必须重新同步，新列才会进入模板渲染的列白名单。admin 进程会按 `auto_sync_interval_min` 定期对**已登记为本源**的表做整列重同步，自动完成这件事。重同步的规则：

- 本地的敏感度和 `masked` 标记照常保留；
- 远端**新开放的表**不会被自动拉进来，仍然需要人工接入；
- 远端已经查不到的表只报告 `not_found`，不会删除本地的元数据。

每一轮自动同步都会写一条审计（`admin.data_source.auto_sync`）。远端类的失败会记为 `ok=False`，但不会影响 admin 进程。网关进程不运行这个循环。

批量对比和同步需要逐表调用 `/tables/{name}`，比较容易触发远端限流。被限流时，后台会按 `Retry-After` 稍等后重试：最多重试 3 次，单次最多等待 10 秒。

## 7. 实现建议

- 自己实现一套只读防护：仅允许 SELECT、按应用做表 ACL、强制 LIMIT。网关的防护在前，但远端不要依赖它。
- 使用 DuckDB 方言，或者至少兼容 `SELECT * EXCLUDE (...)`；用其他方言时在配置里声明 `dialect`。否则配置了禁列或行过滤的角色在查询远程表时会失败。
- 返回稳定的 `request_id`，方便和网关审计对账。
- 在 `meta` 中返回数据截至时间 `as_of` 和仍可能变动的月份 `stale_months`，帮助 agent 正确表述数据的新鲜度。
