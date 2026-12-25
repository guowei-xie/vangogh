# vangogh 架构与设计

> 本文介绍 vangogh 的架构、核心模块、数据模型、接口契约与安全设计，面向想读懂、扩展或二次开发本项目的工程师。
> 实现细节一律以代码为准，文中给出了对应的源文件位置。

## 目录

1. [要解决的问题](#1-要解决的问题)
2. [总体架构](#2-总体架构)
3. [客户端插件](#3-客户端插件)
4. [MCP 网关](#4-mcp-网关)
5. [角色包与内容资产](#5-角色包与内容资产)
6. [反馈飞轮与 data-collector](#6-反馈飞轮与-data-collector)
7. [运营后台](#7-运营后台)
8. [鉴权与权限](#8-鉴权与权限)
9. [SQL 安全](#9-sql-安全)
10. [远程数据源](#10-远程数据源)
11. [数据模型](#11-数据模型)
12. [接口契约](#12-接口契约)
13. [关键流程](#13-关键流程)
14. [脱敏、审计与可观测性](#14-脱敏审计与可观测性)
15. [技术栈与代码结构](#15-技术栈与代码结构)
16. [术语表](#16-术语表)

---

## 1. 要解决的问题

一个数据分析团队通常有多个岗位，比如经营分析、运营分析、财务分析。每个岗位都有自己的常用表、指标口径、分析方法和交付格式。把 AI 助手引入日常分析后，会遇到三个问题：

1. **知识难以复用**：资深分析师的口径和方法散落在文档里或只在脑子里，AI 和新人只能重新踩坑。
2. **迭代慢，而且会失真**：口径改了，旧文档还在被引用，不同人、不同会话得出的结论不一致。
3. **数据权限粗放**：把数据库账号直接交给 AI 客户端，表、列级管控和审计都无从谈起。

vangogh 的思路如下：

- 在 Claude Code / Codex 里用**自然语言**完成数据分析。
- 按**岗位角色**自动装载对应的口径、SQL 模板、分析方法和交付工作流（即**角色包**）。
- 所有业务数据访问都由网关代为执行，网关强制做表/列 ACL、AST 校验和审计。
- 使用中发现的问题和经验，由客户端子代理提炼成**结构化候选变更**，回流到后台复核。
- 用户侧对更新**无感**：每次会话启动时自动拉取最新角色包。
- 个人使用习惯保存在本地，角色包更新不会覆盖它，也可以跨端同步。

明确不做的事：可视化报表渲染（结果以表格返回）；IM 集成，可选的飞书登录和通知除外；三种已适配客户端以外的客户端。

---

## 2. 总体架构

```
┌──────────────────────────────────────────────────────────────────┐
│      用户侧（Claude Code / Codex 客户端）                          │
│  vangogh 插件壳（薄壳，不含业务知识）                               │
│    ├─ SessionStart hook：同步角色包 + 注入角色索引与 preferences   │
│    ├─ data-collector 子代理：模型自驱的反馈采集                     │
│    ├─ MCP 配置：指向网关，token 在连接时由 helper 现取              │
│    └─ ~/.vangogh/：token · cache/<role>.json · preferences.md      │
└───────────────────────────┬──────────────────────────────────────┘
                            │ HTTPS + Authorization: Bearer <token>
                            ▼
┌──────────────────────────────────────────────────────────────────┐
│           MCP 网关（唯一数据出口）                                  │
│  模型可见 7 个：list_role_packs · list_tables · describe_table ·    │
│        check_role_reachability · run_template_sql · run_query ·   │
│        submit_feedback；另有 6 个只供插件脚本调用                   │
│  横切：Token 鉴权 · 表/列 ACL · SQL AST 校验 · 限流 · 审计          │
│  Transport：REST `POST /mcp/v1/{tool}` + MCP `POST /mcp/v1`        │
│  对外：/api/v1（数据应用，默认关闭）· /download（插件包）            │
└─────┬───────────────┬─────────────────┬──────────────────────────┘
      │ read_only      │ HTTPS + API key │ 读写
      ▼                ▼                 ▼
┌──────────────┐ ┌──────────────┐ ┌────────────────────────────────┐
│ 业务库（只读）│ │ 远程数据源    │ │  平台 MySQL                     │
│ DuckDB/MySQL │ │（SQL-over-   │ │  tokens · role_packs · 资产     │
└──────────────┘ │ HTTP，可选） │ │  feedback · audit_log 等        │
                 └──────────────┘ └────────────────────────────────┘
                                              ▲
┌─────────────────────────────────────────────┴────────────────────┐
│           运营后台（FastAPI + Vue 3 SPA，同进程同端口）              │
│  Token · 表元数据 · 内容资产 · 角色包编排 · 全局 Agent ·             │
│  反馈池 · 素材池 · 提案池 · 审计 · 运营分析 · 数据应用 · 插件发放    │
└──────────────────────────────────────────────────────────────────┘
```

### 2.1 关键设计决策

- **Token 化授权**：一个用户一个 token，一个 token 可以绑定多个角色包，由运营在后台签发。
- **网关代为执行**所有业务 SQL。客户端手里没有数据库凭证，也拿不到数据文件。
- **单插件壳，角色包由服务端动态下发**：会话启动时按 token 拉取对应角色的 system_prompt、SQL 模板、口径和表清单。
- **个人习惯文件常驻本地**：与角色包物理分离，覆盖式更新永远不会冲掉个人偏好。
- **平台数据放 MySQL，业务数据只读**：本地业务库可选 DuckDB 单文件（默认）或 MySQL，由 `[business_db] engine` 决定。也可以接入远程 SQL-over-HTTP 数据源（见 §10）。
- **表元数据靠 schema 反射**，运营再补中文名、口径和敏感度。
- **references 三件套**：tables / metrics / methods.md 在 compose 时自动派生，是只读产物。
- **data-collector 输出结构化候选变更**：复核反馈就是复核 diff。
- **data-collector 全局化**：作为 SystemAgent，所有角色共用一份 active 版本，在后台单点维护。
- **工作流是独立资产**：交付工作流和 system_prompt / metric / method / sql_template 同构，被角色包按需挂载。

---

## 3. 客户端插件

### 3.1 目录结构

```
plugins/
├── _shared/                  # 跨端共享：method invoker / 偏好同步 / 导出 / 探针 / MCP 命名 / 自更新 / Windows 兼容
├── claude-code/vangogh/
│   ├── .claude-plugin/       # plugin.json + marketplace.json
│   ├── hooks/hooks.json      # hooks 走文件分发
│   ├── hooks/                # session-start.sh（pre-tool-use.sh 是兼容 0.1.0 的空占位）
│   ├── .mcp.json             # 地址在打包时写入；token 由 headersHelper 连接时现取
│   ├── agents/               # data-collector.md 在打包时生成，运行时由网关版本覆盖
│   ├── commands/             # token-set / ask / collect / doctor / role-status / prefs-* / update
│   ├── scripts/              # bootstrap.sh / commands/ / mcp_headers.sh / collect_stage.py / pref_tune.py / install-desktop.*
│   └── skills/onboarding-wizard/
└── codex/vangogh/            # .codex-plugin/plugin.json + hooks / skills / scripts（入口 vangogh.sh / vangogh.cmd）
```

### 3.2 设计原则

- **薄壳**：插件代码不包含任何业务知识、SQL 或口径。
- **本地状态尽量少**，只有三类文件：
  - `~/.vangogh/token`（权限 600）
  - `~/.vangogh/cache/`：每个角色一份 `<role_code>.json`（离线降级用），外加全局 agent 缓存
  - `~/.vangogh/preferences.md`（用户私有，永不覆盖）
- **按会话装载**：
  - Claude Code 把角色包写成插件目录下的技能 `skills/vangogh-role-<role>/`，不写进用户的项目目录；
  - Codex 启动时只注入一句常驻说明，角色内容在后台同步到缓存，用到 `vangogh-ask` 时再加载。

### 3.3 SessionStart hook

1. 检查 token。缺失时注入提示，告诉用户运行 `/vangogh:token-set <token>`。
2. 调用 `bootstrap.sh`：按 token 增量拉取所有已授权的角色包（按 `local_version`），网关不可达时使用本地缓存。
3. 按 checksum 增量拉取全局 SystemAgent `data-collector`，写到插件自带的 `agents/` 目录。Claude Code 只注册插件自带的 agents。
4. 从缓存派生插件自带的角色 skills：`SKILL.md`、`references/{tables,metrics,methods}.md`、`sql-templates/`、`methods/`、`report-templates/`。
5. 只注入一段简短的角色索引，角色的 system_prompt 和参考资料放在各自的 skill 里，由 agent 按任务加载；与取数无关的会话不受影响。调用 MCP 时通过 `role_code` 指定角色。
6. 用户启用了个人偏好时一并注入，让个人偏好覆盖默认行为。

降级：网关不可达且本地没有缓存时，注入一条告警并 `exit 0`，不阻断会话。

### 3.4 token 的存放与使用

- token 只存在 `~/.vangogh/token`（权限 600），**不写进任何客户端配置文件**。
- MCP 配置里登记的是 helper 脚本，客户端每次连接时运行它现读 token。因此换 token 不用重启，备份或分享配置文件也不会带出 token。
- 0.1.0 的 PreToolUse 写保护钩子已在 0.2.0 移除：它在每次 Bash / 改文件时都要运行，而数据权限始终由网关强制执行，不依赖它。

### 3.5 Slash 命令

| 命令 | 行为 |
|---|---|
| `/vangogh:token-set <token>` | 写入 `~/.vangogh/token`（权限 600） |
| `/vangogh:ask [--roles a,b] <q>` | 显式发起问答；`--roles` 限定本次任务使用的角色 |
| `/vangogh:role-status` | 对比网关侧角色与本地缓存版本 |
| `/vangogh:prefs-tune` | 建立、梳理个人偏好，从近期使用习惯挖掘偏好；`on` / `off` 开关 |
| `/vangogh:prefs-edit` / `/vangogh:prefs-sync` / `/vangogh:prefs-resolve` | 编辑偏好、与服务端同步、处理同步冲突 |
| `/vangogh:collect` | 显式触发 data-collector 反馈采集（interactive 模式） |
| `/vangogh:doctor` | 自检：token、网关可达性、缓存、data-collector checksum、偏好同步状态 |
| `/vangogh:update` | 立即更新插件（插件也会在后台自动更新） |

### 3.6 个人偏好 preferences.md

- 路径是 `~/.vangogh/preferences.md`，与角色包物理分离。
- 写入通道：用户通过 `prefs-tune` / `prefs-edit` 建立和修改；会话中用户明确提出的习惯由 `append_pref.py` 加锁追加，并告知用户。
- `prefs-tune` 挖掘习惯时，服务端只通过 `get_usage_digest` 返回该 token 本人的调用统计；会话记录只在本机读取。
- **跨端同步**：平台为每个 token 维护一份服务端副本（`user_preferences` 加 revisions 历史），使用乐观锁。
  - 冲突时返回 `PREF_CONFLICT`，客户端落下 `preferences.remote.md` / `preferences.local.md`，交由用户 `prefs-resolve`。
  - 内容上限 1000 字，超出时拒绝写入；已有的超长内容照常可读。
  - 用户可以随时关闭同步。
- 运营在后台**只能观测，不能代写**。

### 3.7 method 可执行脚本

method 资产的 `script_example` **不会**交给 LLM 读了再重写，而是物化成模板，由共享 invoker 直接执行：

```
<插件目录>/skills/vangogh-role-<role>/methods/
├── run.py                # 指向共享 invoker（plugins/_shared/vangogh_run_method.py）
├── <method_id>.py.tpl    # manifest.methods[].script 原文
└── <method_id>.json      # name / params_schema / recommended_deps
```

调用入口是 `python methods/run.py <method_id> '<params_json>'`。invoker 依次完成：

1. 对参数做浅校验：是否必填、类型是否正确、bool 与 int 是否区分；
2. 注入 `params` 字典；
3. 用 subprocess 执行。

执行失败时，首行输出 `VANGOGH_METHOD_ERROR <id> <kind>`，便于上层解析。

### 3.8 离线降级

网关不可达时使用本地 `cache/<role_code>.json`，并在上下文中明确提示「使用本地缓存版本 X（同步于 …）」。

---

## 4. MCP 网关

### 4.1 技术栈

- **框架与协议**：Python 3.11+，FastAPI；MCP Streamable HTTP transport 为自实现，基于 JSON-RPC 2.0，见 `gateway/mcp_jsonrpc.py`。
- **数据库访问**：业务库用 `duckdb` 或 `aiomysql`，由 `common/business_store.py` 按 `[business_db] engine` 分派；平台库用 `aiomysql` + SQLAlchemy；SQL 解析用 `sqlglot`。
- **业务 DuckDB 的打开方式**：以 `read_only` 打开本地单文件，同步 API 通过 `asyncio.to_thread` 执行。
- **库文件替换**：DuckDB 库文件被同步替换后会自动切换到新文件。
- **MySQL 业务库**：连接池 + 会话级只读和 `max_execution_time`；账号应只授予 `SELECT`。
- **断线取消**：客户端断开或取消请求时，正在执行的查询会一并中断。

### 4.2 工具清单

所有工具都在 `gateway/mcp_handlers.py` 的 `TOOL_REGISTRY` 中登记，共 13 个。`tools/list` 只向模型返回前 7 个；其余由插件脚本通过 REST 调用，不占用模型上下文：

| 类别 | 工具 |
|---|---|
| 元数据（模型可见） | `list_role_packs` · `list_tables` · `describe_table` · `check_role_reachability` |
| 取数（模型可见） | `run_template_sql` · `run_query` |
| 反馈（模型可见） | `submit_feedback` |
| 同步（仅脚本） | `get_role_pack` · `get_system_agent` |
| 个人偏好（仅脚本） | `get_preference` · `put_preference` · `set_preference_sync` · `get_usage_digest` |

素材池和提案池的操作不再经过 MCP，统一走后台 REST（运营 skill 用 PAT 调用）。

**结果上限**（只作用于模型通道，配置在当前引擎的配置段）：默认行数 `mcp_default_limit`、总大小 `mcp_max_result_bytes`、单元格长度 `mcp_max_cell_chars`。结果不完整时返回 `truncated: true` 和处理建议，避免模型把样例当成全量。

### 4.3 横切机制

- **Token 鉴权**：每次工具调用都先校验 token，无效返回 401。
- **角色归属校验**：数据类工具必须带 `role_code`，且该角色在 token 的绑定列表内，否则返回 403。
- **ACL 校验**：表级和列级，见 §9。
- **限流**：令牌桶，每个 token 默认 5 次/秒、50 次/分钟，超出返回 429，同时附 `Retry-After` 和 `X-RateLimit-Remaining`。
- **可观测**：所有响应注入 `X-Vangogh-Trace-Id`；5xx 和 429 的错误体里必带 `details.trace_id`。
- **审计**：**每个工具**的每次调用都写入 `audit_log`。
  - 取数和反馈类工具由 handler 自己写完整记录；
  - 其余元数据类工具由两条 transport 共用的 `gateway/tool_audit.invoke_tool` 统一补记；
  - 哪些工具自审计，由 `ToolDef.self_audited` 在注册表中声明，`test_tool_audit_coverage` 守护二者一致，防止同一次调用被重复计数；
  - `[audit] log_all_tools = false` 可以退回到只记录取数和反馈。
- **更新提示**：客户端插件版本落后于已发布版本时，在工具返回前面加一段提示，由 `[client_update]` 控制。
- **SQL 原文**：默认只存摘要；`[audit] log_sql = true` 时，取数类调用在 `details.sql` 中记录实际执行的 SQL（截断到 4 KB）。
- **错误归因**：业务库底层异常按以下专用错误类映射，错误体中带处置建议 `hint`，以及该由谁处理的 `fix_by`（`model` / `user` / `ops`）：
  - `BackendTableMissing`
  - `BackendColumnMissing`
  - `BackendSqlError`
  - `QueryTimeout`
  - `BusinessDbUnavailable`

---

## 5. 角色包与内容资产

### 5.1 角色包结构（服务端返回）

```json
{
  "role": "ecom_ops_analyst",
  "version": "2026.11.09.1",
  "checksum": "sha256:…",
  "change_summary": "修正「GMV」口径：改按实付；新增渠道漏斗模板",
  "system_prompt": "你是电商经营分析师，遵循以下原则：…",
  "references": {
    "tables_md":  "<拼装好的 tables.md>",
    "metrics_md": "<拼装好的 metrics.md>",
    "methods_md": "<拼装好的 methods.md>"
  },
  "sql_templates": [
    {"id": "sql_ecom_channel_funnel", "name": "渠道流量转化漏斗",
     "sql": "SELECT … WHERE t.stat_date BETWEEN '{{ start_date }}' AND '{{ end_date }}' …",
     "params": [{"name": "start_date", "type": "string", "required": true},
                {"name": "end_date",   "type": "string", "required": true}]}
  ],
  "methods": [
    {"id": "mth_ecom_target_gap_attribution", "name": "目标缺口归因",
     "script": "…", "params_schema": [ … ], "recommended_deps": "pandas"}
  ],
  "workflows": [
    {"code": "wf_ecom_gmv_health_check", "name": "GMV 体检",
     "workflow_md": "…",
     "contract": {"sections": ["结论", "达成概览", "缺口归因", "风险提示"],
                  "required_fields": ["month", "gmv", "ach_rate", "gap", "…"],
                  "depends_on_metrics": ["mq_ecom_gmv", "mq_ecom_gmv_ach_rate", "…"],
                  "depends_on_methods": ["mth_ecom_target_gap_attribution"],
                  "route_rule": "用户问「某月 GMV 达成 / 为什么没完成目标」时走本工作流"}}
  ],
  "allowed_tools": null
}
```

字段说明：

- `methods`：只收录 `script_example` 非空的 method；纯文字描述的方法只出现在 `methods_md` 里。
- `workflows`：按 `workflow_codes` 从工作流资产派生，附带 `workflow_md` 和 `contract` 的快照。
- `allowed_tools`：MCP 工具白名单，`null` 表示全部开放。

### 5.2 内容资产与生命周期

两套状态是独立的，不强制统一：

- **内容资产**（metric / method / sql_template / system_prompt / workflow）：
  - 每个 `code` 对应唯一一份内容，只有一个 `enabled` 开关，**编辑即生效**；
  - 停用只会阻止**新的**角色包版本引用它；
  - 每份资产保存 `content_hash`，由 service 在创建或修改时统一重算。
- **角色包版本**（`role_pack_versions`）：只有 `draft → released` 两态。
  - 同一个角色包同一时刻只有一个 released 版本；
  - 版本可以指派（pin）给个别 token。

### 5.3 references 三件套（只读派生）

三件套在 `compose_version` 时于事务内**自动拼装**，后台只能预览，不能编辑：

- `tables.md` ← `tables_meta` 减去 `table_acl` 中的禁列（每个角色包私有）
- `metrics.md` ← 引用的 enabled 指标
- `methods.md` ← 引用的 enabled 方法

```mermaid
flowchart LR
    subgraph CR["内容仓库（单一来源）"]
        M["metric_defs"]
        ME["method_defs"]
        T["tables_meta"]
        WF["workflows"]
    end
    subgraph RP["角色包（引用 + ACL）"]
        MC["metric_codes[]"]
        MEC["method_codes[]"]
        TA["table_acl"]
        WC["workflow_codes[]"]
    end
    subgraph DR["三件套（只读派生）"]
        MM["metrics.md"]
        MEM["methods.md"]
        TM["tables.md"]
    end
    M --> MC --> MM
    ME --> MEC --> MEM
    T --> TA --> TM
    T --> TM
    WF --> WC
```

规则：

1. 字段、口径、方法的增删改与启停**只能在内容仓库里做**。
2. 新版本只能引用 `enabled=true` 的资产，引用停用资产会返回 `ASSET_DISABLED 422`。
3. `table_acl` 是角色包私有的，不进内容仓库。
4. compose 时把每个被引用资产的 `content_hash` 写进 `manifest.asset_hashes`，作为判断版本是否过时的依据。

每个角色的 `system_prompt` 都应规定：**取数前先读 `references/metrics.md` 找口径，找不到就停手**，同时让 data-collector 把「缺口径」整理成候选变更。

### 5.4 过时检测

过时判定在 `impact_svc._stale_reason`：当前资产的 hash 与 manifest 快照不一致时判定为过时，`stale_reason` 取以下之一：

- `content_changed`：内容已改
- `disabled`：资产已停用
- `deleted`：资产已删除
- `missing_snapshot`：manifest 里没有快照

资产列表的 `stale_ref_count`、资产详情的 `references[].is_stale`、角色包版本上的红点，都是实时扫描得到的派生数据，不单独持久化。

---

## 6. 反馈飞轮与 data-collector

### 6.1 data-collector 的定位与触发

- **定位**：一轮分析结束后，把发现的问题和经验提炼成**结构化候选变更**（带 diff）并上报。
- **全局 SystemAgent**：所有角色共用一份 active 版本，在后台单点维护，客户端按 checksum 增量拉取。
- **双模式**：
  - **silent**（模型自驱）：每完成一次实质性的数据分析，做一次「沉淀自检」；命中触发清单就脱敏后静默上报，事后附一句非阻塞告知。每个会话最多一次。
  - **interactive**（用户 `/collect`）：逐条征询用户是否上报，默认全部不勾选。
- **取数闸门**：本会话至少成功调用过一次取数类工具。只做过元数据探查的会话不触发。
- **触发清单**（满足任一即触发）：
  - metrics.md 中找不到所需口径；
  - 多轮试错才拼出可用的 SQL；
  - 出现网关 5xx；
  - 用户纠正过口径、字段或维度；
  - 连续 ≥3 次做出相同的口径或维度选择。
- **红线**：silent 模式下，凡是不能确信已脱敏干净的候选，宁可丢弃也不提交。

### 6.2 候选变更结构

```yaml
batch_id: 2026-11-09T14:33:00+08:00:ecom_ops_analyst   # 幂等键
source_session: <transcript_hash>                        # 不含明文 transcript
target_role_pack: ecom_ops_analyst
candidate_changes:
  - id: C1
    category: sql_template            # metric | sql_template | method | table_doc | system_prompt | workflow
    summary: "新增按渠道拆分的退款率模板"
    change_type: add                  # add | modify | remove
    diff_or_new: |
      + SELECT channel_code, AVG(is_refund) AS refund_rate FROM dwd_order_detail …
    risk: "需按 MAX(dt) 取最新快照"
```

`submit_feedback` 对候选做以下校验：

- 必填字段：`id` / `category` / `summary` / `diff_or_new`；
- category 走白名单；**禁止 `preference` 类**，偏好只能走偏好同步接口；
- 每批 ≤5 条；
- `id` 去重；
- 以 `batch_id` 作为幂等键。

### 6.3 三级流转

```mermaid
flowchart LR
  F[反馈池 feedback] -->|逐条采纳| M[素材池 feedback_materials]
  F -->|忽略| X[留档]
  M -->|推提案| P[提案池 change_proposals]
  P -->|apply| A[写回内容资产<br/>重算 content_hash]
  P -->|reject| X
  A --> S[引用它的角色包版本标「过时」] --> R[compose 新版本 → 设为发布中]
```

- **反馈池**：对候选逐条决定「采纳」或「忽略」。只要有一条采纳，就沉淀为**一条素材**；此时还**不改资产**。
- **素材池**：可以被多个提案复用，记录 `consume_count` 和 `last_proposal_id`，支持归档和恢复。
- **提案池**（`ChangeProposal` + `Revisions`）：
  - 每条提案锁定一个目标资产，`target_kind` 可以是 metric / method / sql_template / system_prompt / workflow / table_doc / role_pack_version；
  - 一条提案下可以挂多份 revision，来源有 `candidate`（素材原稿）、`agent`（模型二次整理）、`human`（运营手编）；
  - 状态流转：`draft → proposed → merged / rejected`。
- **apply**：在事务内把选中的 revision 写入目标资产并重算 hash，提案置为 merged，素材置为 consumed。
  - 目标是 `role_pack_version` 的提案，apply 后只生成**草稿版本**；
  - 目标是全局 Agent 的提案，apply 后只生成 draft。

提案上记录两个人：

- `created_by`：提交人。后台入口取登录名；MCP 入口取已验证 token 的 `actor_label`，**不采信**客户端自报的 agent 标签。
- `reviewer`：apply 或 reject 的处置人。

### 6.4 角色运营（数据域隔离）

一个角色包可以和一个后台账号 1:1 绑定为「角色运营」。

- 绑定后，该账号在后台**只能**看到和处理本角色包的反馈、素材、提案与版本；
- 绑定时会自动挂载内置后台角色 `role_pack_operator`；
- 范围由 `admin/services/scope_svc.py` 收敛，不靠权限码：提案的影响范围只包含本角色包时才能合入；影响到其他角色包时只能参与修订；全局资产一律拒绝；
- 组装和发布版本时，表 / 列范围不得超出本角色包当前已发布的版本。

---

## 7. 运营后台

### 7.1 技术栈与部署

- 后端是 FastAPI，与网关是两个独立进程，入口为 `vangogh-admin`。
- 前端用 Vite + Vue 3 + Element Plus + Pinia，另有 Monaco Editor 和 markdown-it，源码在 `src/vangogh/admin/web/`。
- 构建产物 `dist/` 由 admin 进程通过 `StaticFiles` 挂载，与 `/admin/api/v1/*` 同端口、同源。
- 对外子路径由 `[admin] public_prefix` 配置：后端中间件负责剥掉前缀，前端在运行时探测自己的 base。

### 7.2 模块清单

| 模块 | 关键功能 |
|---|---|
| 工作台 | 待办存量：待审反馈 / 待加工素材 / 待复核提案 / 近 7 日合入，以及底数卡片 |
| 运营分析 | 按分析对象分三页：`/analytics/client`（人）、`/analytics/data-apps`（对外系统）、`/analytics/flywheel`（内容流转）；数据来自 `audit_log`，按天或按周分桶，窗口上限 180 天 |
| Token 管理 | 新建、追加绑定、`PUT /tokens/{id}/roles` 全量替换、重置、吊销、改有效期 |
| 表元数据 | 只读探查业务库 `information_schema`，以 `table_doc` 提案入库，再补中文名、口径、敏感度；支持下线和恢复 |
| 业务库探查 | `POST /_introspect/duckdb/query` 执行一次性只读 SQL，需单独权限 `duckdb.query`，每次调用都写审计 |
| 内容资产 | 五类资产单版本 CRUD + 启停，带引用情况和过时红点 |
| 角色包编排 | 选择资产 + system_prompt + workflows，配置 `table_acl`，compose 出草稿后再发布、指派或下线 |
| 全局 Agent | SystemAgent 的版本流：draft → active → archived |
| 反馈 / 素材 / 提案 | 见 §6 |
| 资产全景 | 用户、角色包、资产、表、数据源、数据应用的关系图，附带治理问题和窗口热度 |
| 审计中心 | 按 token、角色、表、时间检索工具调用 |
| 后台用户与角色 | RBAC，见 §8.2 |
| 用户偏好 | 只读观测 |
| 数据应用 | 对外只读取数服务：应用级 ACL、模板白名单、API key、在线试跑、审计 |
| 远程数据源 | 只读展示配置、健康检查、结构对比、表元数据同步（见 §10） |
| 插件包发放 | 各渠道构建产物的版本、sha256 和下载链接（只读） |

---

## 8. 鉴权与权限

### 8.1 分析师 Token

- **每个 `user_label` 全局只有一条 token**。换明文用「重置」；吊销之后，这个 user_label 不能再签发新 token。
- 一个 token 可以绑定 N 个角色包。
- 明文是随机 32 字节做 base64url 编码，**库里只存 SHA256**，明文只在生成时返回一次。
- 默认有效期 90 天，可以改为永久有效。

鉴权流程：

```
Authorization: Bearer <token>
  → SHA256(token) → 查 tokens（status=active 且未过期）
  → 取 token_role_packs → 校验请求的 role_code 归属
  → 取该角色的 ACL 注入请求上下文
```

### 8.2 后台账号（Admin RBAC）

**登录通道**由 `[auth] providers` 控制：

- `local`：本地账号，默认开启。
  - 用户名 + 密码，密码用 `hashlib.scrypt` 加盐哈希，比对用常量时间比较（见 `common/passwords.py`）。
  - `POST /auth/local/login` 签发会话令牌。
  - 失败时一律返回 `AUTH_INVALID_CREDENTIALS 401`，不区分具体原因，以防用户名枚举。
  - 同一用户名 + IP 连续失败 5 次后，5 分钟内返回 429。
- `lark`：飞书 OAuth，可选。
  - 需要 `[lark] enabled=true`；
  - 首次登录按 `lark_open_id` 自动建号，新账号没有任何权限；
  - `[lark] super_open_ids` 可以指定超管。
- `GET /auth/status` 返回当前已启用的通道，前端据此渲染登录页。

**凭据**：

- 两种登录方式都签发同一种会话令牌（`kind=session`）。
- 运营 skill 和脚本使用个人访问令牌（PAT，`kind=pat`），在「后台用户」详情页签发。

**首个超管**：

```bash
vangogh-admin create-superuser --username admin [--display-name 管理员] [--password …] [--update-existing]
```

- 密码依次取 `--password`、环境变量 `VANGOGH_ADMIN_PASSWORD`、交互输入。
- 账号已存在时默认报错；加 `--update-existing` 会重置密码、设为超管并启用。

**principal 解析**：

```
Bearer → admin_tokens（active 且未过期）→ admin_users（active）
  → is_super（或命中 super_open_ids）→ 全部权限
  → 否则 admin_user_roles → admin_roles → admin_role_permissions 聚合权限码
→ require_perm("xxx.read|write")：超管 bypass；命中任一 code 放行；否则 PERMISSION_DENIED 403
```

**权限码**：

- 按模块分 read / write 两档，真源是 `common/permissions.py`；
- 未登记的权限码在入库时返回 `UNKNOWN_PERMISSION 400`；
- 权限表见 [admin-guide.md](admin-guide.md#附录-a权限码)。

**账号管理接口**：

- `POST /admin-users`：新建本地账号；
- `POST /admin-users/{id}/reset-password`：重置密码，同时使该账号的全部会话失效，PAT 不受影响；
- 涉及超管身份的操作都要求操作者本身是超管：新建超管、授予或收回超管、重置超管的密码。

**其他规则**：

- **缓存**：principal 在进程内缓存 60 秒；写动作会显式让缓存失效。
- **自锁守护**：不能在同一个请求里禁用自己，也不能收回自己的超管身份，否则返回 `ADMIN_SELF_LOCKOUT 409`。
- **actor 注入**：`reviewer` / `author` / `created_by` / `updated_by` / `archived_by` 这类字段一律由路由层取自 principal，请求体中的同名字段不接受。网关侧同理，取 token 的 `actor_label`。

---

## 9. SQL 安全

### 9.1 防御层次

| 层次 | 实现 | 作用 |
|---|---|---|
| 网络 | 客户端不能直连数据库，必须经过网关 | 隔离 |
| 引擎 | DuckDB 以 `read_only` 打开；MySQL 用只读账号 + 只读会话 | 兜底 |
| AST | 用 sqlglot 按目标数据源的方言解析后做白名单校验 | 主防线 |
| 重写 | 把受限表的引用替换为已裁列、已过滤的子查询 | 列/行范围的执行层 |
| 强制 | 注入 LIMIT，禁止多语句，禁止访问系统库 | 兜底 |
| 审计 | 记录全部调用 | 事后追溯 |

### 9.2 AST 校验规则

`validate_sql(sql, role_acl, …)` 定义在 `common/sql_guard.py`，按以下顺序校验。**校验用的方言必须与执行端一致**，否则两边对字符串和引号的理解不同，可能绕过 ACL；本地表取 `business_store.dialect()`，远程表取该数据源的 `dialect`。

1. 解析失败 → `SQL_PARSE_FAILED`。
2. 只允许 `SELECT` / `WITH`，其余语句 → `FORBIDDEN_STMT`。
3. 禁用危险函数 → `FORBIDDEN_FUNC`。
4. 禁止访问系统库：`information_schema` / `pg_catalog` / `system` / `temp`。
5. 表 ACL：表不在 `allowed_tables` 中 → `FORBIDDEN_TABLE`。
6. 列 ACL 采用**黑名单语义**。
   - 默认可以查授权表的全部列；管理员用 `"!列名"` 显式禁列，查询命中禁列 → `FORBIDDEN_COLUMN`。
   - 这一步只在能判断出列属于哪张表时生效，包括无前缀的单表查询、以表名或表别名做前缀的列。
7. **受限表重写**：配置了禁列或行过滤的表，在 SQL 中**每个引用点**都替换为 `(SELECT * EXCLUDE (禁列) FROM t WHERE 行过滤) AS 原别名`。MySQL 没有 `EXCLUDE`，改用按表元数据展开的显式列清单；没登记列清单的表会直接拒绝。
8. 强制 LIMIT：未指定时注入默认值（模型通道 5000，其他通道 1000），上限 10000，均可配置。
9. MySQL 方言额外拒绝双引号标识符（MySQL 会当成字符串常量，静默算错）和带库名前缀的表名。

### 9.3 受限表重写

```sql
-- 角色配置：dwd_order_detail 禁 pay_amount，行过滤 platform <> 'PC'
SELECT o.pay_amount FROM dwd_order_detail o JOIN dim_channel c USING (channel_code)
-- 重写后
SELECT o.pay_amount
FROM (SELECT * EXCLUDE (pay_amount) FROM dwd_order_detail WHERE platform <> 'PC') AS o
JOIN dim_channel c USING (channel_code)
```

两层防护的职责是刻意分开的：

| 层 | 作用 | 覆盖范围 |
|---|---|---|
| 检查层（§9.2 第 6 条） | 直接抛 `FORBIDDEN_COLUMN`，**错误信息准确**，也不用走一趟引擎 | 能判断出列归属的形态 |
| 重写层 | 禁列在作用域内根本不存在，**真正拦得住** | 其余形态：多表无前缀、UNION、派生表的输出列 |

其他要点：

- **禁列与真实列取交集**：对不存在的列做 `EXCLUDE` 会报错，取交集后，过期的禁列配置自然退化成无操作。代价是这道保护会静默失效，需要由运营 skill 的审计项 `table_acl_stale_deny` 来发现。
- **零开销**：没有任何限制的角色，SQL 逐字节保持不变。
- **错误回译**：被重写拦下的禁列，底层会报列不存在。`query_service._reclassify_denied_column` 识别出这种情况后，改抛 `FORBIDDEN_COLUMN`。这是尽力而为的回译，不作保证。
- **行级过滤**：`row_filter_sql` 是静态 SQL 片段，挂在每个引用点自己的子查询上。因此 UNION 和自连接都能正确过滤。

### 9.4 模板渲染层

`render_template()`（`gateway/query_service.py`）是三条取数链路共用的**唯一渲染入口**：

- MCP `run_template_sql`
- 对外 `/api/v1/templates/{code}/run`
- 后台 dry-run

安全内核在 `common/template_render.py`。

| 模式 | 触发条件 | 行为 |
|---|---|---|
| `legacy` | 模板中没有 Jinja 定界符 | `:name` 替换为安全字面量，完全不经过 Jinja |
| `jinja` | 模板中含 `{{` / `{%` / `{#` | 沙箱渲染 + 参数绑定校验 + 标识符白名单；**要求 `params_schema` 非空** |

参数出现的位置不同，防护方式也不同：

- **值位置**（`= '{{ x }}'`）：用 `finalize` 钩子把 `'` 转义为 `''`。外层引号由模板自己提供，finalize 不加。
- **标识符位置**（`GROUP BY {{ c }}`）：这里转义无效，只能靠白名单，依次过三道检查：
  1. 字符集正则；
  2. 成员集合：参数声明的 `enum`，或授权表的列全集；
  3. 扣除禁列：取所有授权表禁列的并集。

**静态检查**（`lint_template`）在渲染时和提案入库时各执行一次：

| 规则 | 内容 |
|---|---|
| R1 | AST 节点白名单：`{{ }}` 中只能是裸参数名；禁用方法调用、过滤器、`set`、`include` / `import`、属性访问（`loop.*` 除外） |
| R2 | `{% for %}` 的迭代源只能是已声明的数组参数 |
| R3 | 按 AST 判定参数位置：两侧紧贴 `'` 为值位置，否则为标识符位置 |
| R4 | `identifier` 声明必须与实际位置一致 |
| R5 | 禁止 `E'...'` / `U&'...'` 前缀，否则反斜杠转义会击穿引号加倍 |
| R6 | 数组参数不能直接 `{{ }}` 输出 |
| R7 | Jinja 模式下不能残留 `:name` |
| R8 | 没有 `{% if %}` 守卫的数组参数不能为空 |

**渲染期约束**：

- 使用 `StrictUndefined`；
- 清空 globals；
- 限制数组元素个数和渲染结果的字符数；
- 可选参数未提供时填入 `OMITTED` 哨兵：在 `{% if %}` 中判假，落到输出位置则报错。

**配置**在 `[template_render]` 段：

- `jinja_enabled`：应急降级开关；
- `max_array_items`、`max_rendered_chars`：数组元素和渲染结果的上限；
- `strict_unknown_params`：是否拒绝未声明的参数。

> **不要把 `validate_sql` 当作参数注入的防线**。它保证不了「参数改变了 SQL 形状」这类攻击，比如篡改分组维度、绕过过滤条件。真正的防线是渲染层的转义和白名单。

---

## 10. 远程数据源

除了本地业务库，网关还可以接入实现了 [远程数据源协议](remote-source-protocol.md) 的 SQL-over-HTTP 服务。

- **配置**：`[data_source.<code>]` 段，一段对应一个源，**配置文件是唯一真源**，后台只读展示。
- **路由**：`validate_sql` 通过后，按 `tables_meta.source_code` 决定发往哪里：
  - 全部是本地表 → 本地业务库；
  - 全部属于同一个远程源 → 整条 SQL 转发到该源的 `POST /query`；
  - 混合引用 → `CROSS_SOURCE_JOIN 400`。
- **防护不减层**：本地的 AST、ACL、行过滤、LIMIT 照常先执行；远端自己的防护是第二道闸；脱敏仍按本地 `columns_json[].masked` 在网关执行。
- **fail-closed**：配置段缺失或已禁用时返回 `DATA_SOURCE_UNAVAILABLE`，绝不回落到本地。
- **新鲜度**：响应中多一个 `source_meta`，包含 `source` / `as_of` / `stale_months` / `caveats` / `request_id`。
- **探活**：`check_role_reachability` 对远程表只校验配置是否可用，不会消耗远端的限流配额。
- **元数据同步**：后台通过 `/me`、`/tables`、`/tables/{name}` 做健康检查和结构对比，把远端列字典 upsert 进 `tables_meta`。
  - 本地的敏感度和列级 `masked` 标记不会被覆盖；
  - 同名但来源不同的表会被跳过，并报告为 conflict。
- **自动重同步**：admin 进程按 `auto_sync_interval_min` 定期刷新已登记表的结构，远端新增的动态列由此自动落地。

---

## 11. 数据模型

平台库是 MySQL 8.0+，所有表都带 `vangogh_` 前缀。类型和约束以 `src/vangogh/common/models.py` 及迁移 `0001_initial` 为准。

```sql
-- 1. 分析师授权
tokens              (id, token_hash UNIQUE, user_label UNIQUE, expires_at,
                     status(active/revoked/expired), oa_ref(审批单号，可选),
                     created_at, revoked_at, last_used_at, first_used_at)
token_role_packs    (token_id, role_pack_id, granted_at, granted_by, oa_ref,
                     pinned_version NULL, PK(token_id, role_pack_id))

-- 2. 角色包与版本
role_packs          (id, code UNIQUE, name, description, current_version,
                     status(draft/active/archived))
role_pack_operators (role_pack_id ↔ admin_user_id，1:1 角色运营绑定)
role_pack_versions  (id, role_pack_id, version, manifest_json, checksum,
                     status(draft/released), change_summary, released_at,
                     UNIQUE(role_pack_id, version))

-- 3. 内容资产（code 唯一 + enabled + content_hash）
sql_templates · metric_defs · method_defs · system_prompts · workflows

-- 4. 表元数据与 ACL
tables_meta         (name PK, schema_name, columns_json, sensitivity, description,
                     last_synced_at, source_code NULL, enabled)
table_acl           (role_pack_id, table_name, allowed_columns, row_filter_sql,
                     PK(role_pack_id, table_name))

-- 5. 反馈飞轮
feedback · feedback_materials · change_proposals · change_proposal_revisions
feedback_lark_messages   -- 可选：飞书通知卡片与反馈的映射

-- 6. 全局 Agent / 偏好
system_agents       (name, version, content_md, checksum, status(draft/active/archived))
user_preferences · user_preference_revisions

-- 7. 审计
audit_log           (token_hash, role_pack_id, role_code, tool, payload_hash, tables,
                     ok, err_code, latency_ms, rows_returned, details JSON, ts, data_app_id)

-- 8. 后台 RBAC
admin_users         (id, username UNIQUE, password_hash NULL, display_name,
                     lark_open_id UNIQUE NULL, lark_union_id, lark_email,
                     is_super, status(active/disabled), last_login_at, …)
admin_tokens        (kind(session/pat), token_hash, user_id, expires_at, status, …)
admin_roles · admin_role_permissions · admin_user_roles

-- 9. 数据应用（对外取数）
data_apps · data_app_api_keys · data_app_table_acl · data_app_templates
```

几点说明：

- `audit_log.payload_hash` 只存 hash。SQL 原文默认不存；打开 `[audit] log_sql` 后写入 `details.sql`。
- `permission_code` 是应用侧常量，不建字典表；写入前由 service 用白名单校验。

---

## 12. 接口契约

### 12.1 MCP 工具签名（节选）

数据类工具必须显式传 `role_code`；元数据、偏好、提案类工具按 token 维度生效。

| 工具 | 入参 | 出参 |
|---|---|---|
| `list_role_packs` | — | `[{code, name, current_version}]` |
| `get_role_pack` | `{role_code, local_version}` | 完整角色包 JSON，或 `{status:"not_modified"}` |
| `list_tables` | `{role_code}` | `[{name, description, sensitivity}]` + `warnings` |
| `describe_table` | `{role_code, table}` | 字段清单（中文名、口径、可见性）+ 脱敏后的样例 |
| `run_template_sql` | `{role_code, template_id, params}` | `{columns, rows, row_count, elapsed_ms, effective_limit, …}` |
| `run_query` | `{role_code, sql}` | 同上 |
| `check_role_reachability` | `{role_code}` | `{tables_ok, tables_unreachable:[{table, code, hint}]}` |
| `get_system_agent` | `{name, local_checksum?}` | `{name, version, content_md, checksum}` 或 `not_modified` |
| `submit_feedback` | `{role_code, batch_id, source_session_hash, candidates}` | `{accepted, deduped, feedback_id}` |
| `get_preference` / `put_preference` | `{local_version?}` / `{base_version, content, source_client}` | 乐观锁同步；冲突时返回 `PREF_CONFLICT 422` |

### 12.2 HTTP 形态与错误码

```
POST {gateway_url}/mcp/v1/<tool_name>      # REST 形态
POST {gateway_url}/mcp/v1                  # MCP JSON-RPC 形态
Authorization: Bearer <token>
```

错误体：`{"error": {"code": "...", "message": "...", "details": {...}}}`

| code | HTTP | 含义 |
|---|---|---|
| TOKEN_INVALID | 401 | token 不存在、已吊销或已过期 |
| ROLE_NOT_GRANTED | 403 | token 有效，但未被授权该 role_code |
| FORBIDDEN_TABLE / FORBIDDEN_COLUMN | 403 | 表或列越权 |
| SQL_PARSE_FAILED | 400 | SQL 语法错误 |
| FORBIDDEN_STMT / FORBIDDEN_FUNC | 403 | 非 SELECT 语句 / 调用了危险函数 |
| RATE_LIMITED | 429 | 触发限流 |
| QUERY_TIMEOUT | 504 | 查询超时 |
| TEMPLATE_NOT_FOUND | 404 | 模板不存在，或不属于该角色 |
| TEMPLATE_SCHEMA_REQUIRED / TEMPLATE_UNSAFE / TEMPLATE_PARAM_INVALID | 422 | 模板未声明参数 / 违反安全规则（`details.rule`）/ 入参不合法 |
| TEMPLATE_IDENTIFIER_WHITELIST_UNAVAILABLE / TEMPLATE_ENGINE_DISABLED | 503 | 缺少列元数据 / Jinja 渲染被降级关闭 |
| FEEDBACK_* | 422 | 反馈候选校验失败 |
| CROSS_SOURCE_JOIN | 400 | 一条 SQL 跨了多个数据源 |
| REMOTE_QUERY_REJECTED | 400 | 被远端防护拒绝 |
| DATA_SOURCE_AUTH_FAILED | 502 | 远端拒绝了本平台的凭证 |
| DATA_SOURCE_UNAVAILABLE / DATA_NOT_READY | 503 | 远端不可用 / 远端底表未就绪 |
| INTERNAL_ERROR | 500 | 兜底错误 |

### 12.3 管理后台 REST（前缀 `/admin/api/v1`）

所有路由都走 `require_perm(...)` 鉴权。主要端点分组如下：

- **登录与会话**：
  - `GET /auth/status`、`POST /auth/local/login`
  - `/auth/lark/*`（可选）
  - `GET /session`、`GET /permissions`
- **后台用户与角色**：
  - `GET|POST /admin-users`、`GET|PATCH /admin-users/{id}`
  - `POST /admin-users/{id}/reset-password`、`POST /admin-users/{id}/rebind-lark`、`POST /admin-users/{id}/{enable|disable}`
  - 个人访问令牌：`/admin-users/{id}/tokens…`
  - 后台角色：`/admin-roles…`
- **Token**：`POST /tokens`、`GET /tokens`、`POST /tokens/{id}/revoke`、`PUT /tokens/{id}/roles`（全量替换）
- **表元数据与探查**：
  - `GET /_introspect/duckdb/tables[/{name}]`、`POST /_introspect/duckdb/query`
  - `GET|PATCH /tables…`
  - `/_introspect/sources…`（远程数据源）
- **内容资产**：`GET|POST /{kind}`、`GET|PATCH /{kind}/{id}`、`POST /{kind}/{id}/{enable|disable}`
- **角色包**：
  - `POST|GET /role-packs`、`GET /role-packs/{code}`
  - `POST /role-packs/{code}/versions`、`…/versions/{ver}/manifest`、`…/release`
  - `PUT …/assignment`、`PUT|DELETE /role-packs/{code}/operator`
- **全局 Agent**：`/system-agents…`
- **反馈飞轮**：`/feedback…`、`/feedback-materials…`、`/change-proposals…`，包括 `revisions` / `select` / `apply` / `reject`
- **观测**：`/asset-graph`、`/audit`、`/analytics/{overview,tools,roles,users,content}`、`/user-preferences…`
- **数据应用**：`/data-apps…`（ACL、模板、keys、audit、dry-run）
- **插件包**：`GET /plugin-builds/channels`

### 12.4 对外只读查数（`/api/v1`，网关）

鉴权方式为 `Authorization: Bearer dak_...` 或 `X-API-Key`。端点有：

- `GET /me`、`GET /tables`、`GET /tables/{name}`、`GET /templates`
- `POST /templates/{code}/run`
- `POST /query`（需要应用开启 `allow_free_sql`）

这组接口默认关闭，开关为 `[external_api] enabled`。

---

## 13. 关键流程

### 13.1 用户首次使用

```
运营在后台按 user_label 检索：
    有 token → 追加绑定角色（PUT /tokens/{id}/roles）
    无 token → 新建并绑定，明文只展示一次，通过安全渠道交给用户
  → 用户安装插件并 /vangogh:token-set <token>
  → 启动会话：bootstrap 拉取角色包 + data-collector + 注入角色索引与 preferences
  → 提问 → AI 按 system_prompt + references + 模板调用 MCP → 网关校验并执行 → 返回结果
  → 满足沉淀条件时，data-collector 提炼候选变更并上报
```

### 13.2 迭代口径

```
后台编辑「GMV」口径 → 保存即生效，重算 content_hash
  → 引用它的角色包版本出现「过时引用」红点
  → compose 新版本 vN（落草稿，自动写入最新 hash 快照）
  → （可选）把 vN 指派给少量 token 灰度验证
  → 设为发布中：vN 变为 released，上一个 released 自动回到草稿
  → 未被 pin 的用户下次启动自动拉取 vN
```

### 13.3 采集飞轮

```
用户问「按城市等级看 8 月退款率」
  → metrics.md 命中「退款率」，tables.md 中「城市等级」字段描述不全
  → 多轮试错才拼出 SQL → data-collector 提炼：
      C1 sql_template：新增「退款率按城市等级」模板
      C2 table_doc：dim_user 补 city_tier 字段口径
  → submit_feedback → 反馈池采纳 → 素材池 → 提案（candidate / agent / human 多份修订）
  → 运营选定修订并 apply → 资产更新 → 重组并发布角色包
```

### 13.4 新版本异常时快速回退

```
vN 上线后错误率上升，或反馈集中出现负面
  → 对 v(N-1) 点「设为发布中」，vN 自动回到草稿
  → 未被 pin 的用户下次启动拉回 v(N-1)
```

---

## 14. 脱敏、审计与可观测性

### 14.1 默认脱敏规则

| 类型 | 替换为 |
|---|---|
| 手机号 | `<phone>` |
| 邮箱 | `<email>` |
| 订单号 | `<order>` |
| 金额（≥1000，需有币种上下文） | `<amt>` |
| 身份证 | `<idcard>` |

- **规则位置**：服务端 `common/masking.py:DEFAULT_RULES`；客户端 `scripts/mask_diff.py` 是它的镜像。
- **一致性**：由 `tests/unit/test_masking_parity.py` 强制两端规则一致。
- **执行位置**：
  - 客户端在调用 `submit_feedback` 前先做脱敏；
  - 网关对 `sensitive` 列和 `masked` 列的结果集自动做掩码。

### 14.2 审计与日志

- `audit_log` 记录每次工具调用：token_hash、角色、工具、payload_hash、涉及的表、成败、错误码、耗时、行数。
- 每一行的来源归属由 `common/audit_source.py` 统一定义，分为客户端、数据应用、运营三类。
- 网关的 access log 是每次调用一行 JSON，所有响应都带 trace id。

### 14.3 风险与对策

| 风险 | 对策 |
|---|---|
| SQL 注入 / 越权 | AST 白名单、受限表重写、只读连接、强制 LIMIT、禁止多语句 |
| Token 泄露 | 库里只存 hash；可一键吊销；有有效期；客户端文件权限 600 |
| 数据出域 | 全量审计；敏感列强制脱敏 |
| 隐私 | 本地脱敏；silent 模式下拿不准就丢弃；interactive 模式默认不勾选 |
| 角色包覆盖个人偏好 | 偏好与角色包物理分离；服务端同步用乐观锁 |

---

## 15. 技术栈与代码结构

| 组件 | 选型 |
|---|---|
| MCP 网关 | Python 3.11 + FastAPI + 自实现 MCP Streamable HTTP + duckdb / aiomysql + sqlglot |
| 运营后台 | Python 3.11 + FastAPI + SQLAlchemy + alembic |
| 前端 | Vite + Vue 3 + Element Plus + Pinia + Monaco Editor + markdown-it |
| SQL 模板 | Jinja2 SandboxedEnvironment |
| 客户端插件 | Bash hooks + Python scripts + Markdown skills |
| 业务库 | DuckDB 单文件（默认）或 MySQL 8.0+，只读 |
| 平台库 | MySQL 8.0+ |
| 依赖与质量 | uv、ruff、mypy（strict）、pytest + pytest-asyncio |

```
src/vangogh/
├── common/    config / db / business_store（duckdb / mysql）/ models / errors / sql_guard / template_render / masking /
│              permissions / passwords / audit_source / lark_client（可选）/ logging
├── gateway/   server / mcp_handlers（TOOL_REGISTRY）/ mcp_jsonrpc / query_service /
│              business_db / remote_source / acl / audit / tool_audit / rate_limit /
│              instructions / cancellation / client_update / usage_digest /
│              external_api/（对外 /api/v1）
└── admin/     server / cli（create-superuser）/ auth / routes/ / services/ / schemas / web/
src/migrations/versions/
plugins/  skills/vangogh-operate/  scripts/  tests/  deploy/config/
```

---

## 16. 术语表

| 术语 | 含义 |
|---|---|
| 角色包（role pack） | 一个分析岗位的完整能力包：system_prompt + 三件套 + SQL 模板 + 方法 + 工作流 + 表 ACL，按版本冻结发布 |
| references 三件套 | tables.md / metrics.md / methods.md，在 compose 时自动派生 |
| 候选变更 | data-collector 提炼出的结构化改动建议（category / diff / 风险） |
| 素材（FeedbackMaterial） | 已采纳反馈沉淀下来的可消费原料，可以被多个提案复用 |
| 提案（ChangeProposal） | 锁定一个目标资产的变更草案，可挂多份修订，apply 后写回资产 |
| content_hash | 内容资产规范化字段的 sha256，用于过时检测 |
| 过时引用 | 角色包版本快照里的资产 hash 与当前不一致，或资产已停用 |
| pin / 指派 | 把某个 token 在某个角色包下固定到特定版本 |
| SystemAgent | 全局系统级 agent（如 data-collector），与角色包解耦 |
| 数据应用 | 对外只读取数服务的调用方，与角色包完全解耦 |
