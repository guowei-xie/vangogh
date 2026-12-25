# Admin REST API 速查

全部路径前缀 `/admin/api/v1`，认证走后台个人访问令牌（PAT）：请求头 `Authorization: Bearer <token>`。令牌解析回签发它的后台账号及其 RBAC 权限。错误体结构：

```json
{"error": {"code": "CP_PAYLOAD_MISSING_FIELD", "message": "...", "details": {...}}}
```

`scripts/vangogh_admin.py` 已封装，本文档供排错与人工 curl 兜底。

## 一、读接口（盘点常用）

| 接口 | 用途 | 备注 |
|---|---|---|
| `GET /metrics` | 指标列表 | 返回 `stale_ref_count`（被 manifest 引用的旧 hash 数） |
| `GET /metrics/{id}` | 指标详情 + 哪些角色包版本在用 | `references` 字段 |
| `GET /methods` / `GET /methods/{id}` | 方法论 | 同上 |
| `GET /sql-templates` / `GET /sql-templates/{id}` | SQL 模板 | 同上 |
| `GET /system-prompts` / `GET /system-prompts/{id}` | 系统提示词 | 与角色包 1:1 |
| `GET /workflows` / `GET /workflows/{id}` | 工作流 | — |
| `GET /tables` / `GET /tables/{name}` | 表元数据（已注册到 `vangogh_tables` 的部分） | name 不是 id；未注册的表返 404 |
| `GET /_introspect/duckdb/tables` | **业务库全表名只读列表**（不落库；路径里的 `duckdb` 是历史名，与当前引擎无关） | 返 `[{name, schema}]`，按表名升序；批量起 `table_doc` 提案前先看面 |
| `GET /_introspect/duckdb/tables/{name}` | **业务库 schema 只读探查**（不落库） | 返 `{name, schema, columns:[{name, type, nullable, cn_name, semantic, masked}], source:"local"}`（`cn_name` 预填列注释）；用于 agent 拼 `table_doc` payload 前拉字段元数据（直接粘到 `columns_json`） |
| `POST /_introspect/duckdb/query` | **业务库受控只读 SQL 探查**（需独立 `duckdb.query` 权限；每次调用落 `vangogh_audit_log`） | 入参 `{sql, limit?}`；返 `{columns, rows, row_count, truncated, limit, elapsed_ms}`；SQL 为 **MySQL 方言**；只读账号 + 只读会话——任何写入 / DDL 会被直接拒成 `BACKEND_SQL_ERROR`；用途仅限提案验证与小样探查，**不可作为生产取数** |
| `GET /role-packs` | 角色包列表 | 含 current_version |
| `GET /role-packs/{code}` | 角色包详情 + 全部版本 | 含每个版本的 pinned_count |
| `GET /role-packs/{code}/versions/{version}/manifest` | 某版本 manifest 快照 | 用于看引用了哪些资产 |
| `GET /role-packs/{code}/bound-tokens` | 该角色包绑定的 token | — |
| `GET /system-agents?name=data-collector` | 全局 agent 列表（含 active/draft/archived） | 包装在 `inventory system-agents --group` 里默认按 name 聚合 |
| `GET /system-agents/{id}` | 全局 agent 详情（含 content_md） | 单个 id 来自上面列表 |
| `GET /feedback?status=new` | 反馈池 | 可按 status 过滤；`new / accepted / rejected` |
| `GET /feedback/{id}` | 单条反馈含 candidates_json | — |
| `GET /feedback-materials?status=available&target_kind=metric&limit=20` | 素材池列表 | 默认排除 archived；可按状态 / target_kind 过滤 |
| `GET /feedback-materials/{id}` | 素材详情 | 含 candidates 与已生成 proposals |
| `GET /session` | 当前令牌身份（`whoami` 子命令封装） | `bound_role_pack` 非空 = 绑定角色运营，写动作受角色域收敛 |
| `GET /change-proposals?status=proposed` | 提案池 | 可按 status / target_kind 过滤 |
| `GET /change-proposals/{id}` | 提案详情含所有 revisions | 响应含 `affected_role_packs`（该提案影响的角色包 `[{id,code,name}]`，按当前生效版本引用计算）与 `globally_scoped`（true=全局资产）；apply 前用它预判绑定运营会否被 `SCOPE_DENIED` 拦 |
| `GET /content-changes` | 内容变更日志 | 角色包重组依据 |

## 二、写接口（本 skill 实际用到的）

### 直建 ChangeProposal（萃取场景主路径）
```
POST /admin/api/v1/change-proposals
Body:
{
  "target_kind": "metric",
  "target_code": "mq_new_user_7d_retention",
  "kind": "new",                       # new | update
  "summary": "新增 7 日新用户留存指标",
  "base_payload": null                  # update 时可省略，由后端自动从现有资产填
}
→ 200 {"id": <proposal_id>, "status": "draft"}
```

> 该端点为 skill 配套新增；若返回 404，提示用户检查后端是否升级到含 `POST /change-proposals` 的版本。

`kind=update` 时后端会尝试自动从现有资产填 `base_payload`。若自动取 base 的路径在本地环境异常，脚本支持显式传入：

```bash
python3 -m scripts.vangogh_admin propose create \
  --target-kind system_prompt \
  --target-code ops_analyst__system_prompt \
  --kind update \
  --base-payload @base_payload.json \
  --summary "更新系统提示词"
```

### 添加 revision（核心动作）
```
POST /admin/api/v1/change-proposals/{id}/revisions
Body:
{
  "source": "agent",                   # agent | human
  "author": "<reviewer_label>",
  "payload": {                          # 字段集见 data-model.md
    "code": "mq_new_user_7d_retention",
    "name": "新用户 7 日留存率",
    "definition": "T+7 日仍活跃的新用户数 / 当日新用户数",
    "unit": "%"
  },
  "rationale": "<可选，给运营看的理由>",
  "model_name": "<可选>"
}
→ 200 {"revision_id": ..., "proposal_status": "proposed"}
```

### 反馈池采纳（进入素材池）
```
POST /admin/api/v1/feedback/{id}/accept
Body: {"reviewer": "<label>", "reason": "<可选>"}
→ 200 {"ok": true, "material_id": 12, "material_status": "available", "created": true}
```
> 本 skill 不直接 accept——这是运营分流行为。accept 后反馈会进入素材池，不会直接生成 proposal。

### 从素材池生成提案并标记消费（素材池主路径）
```
POST /admin/api/v1/feedback-materials/{id}/propose
Body:
{
  "target_kind": "metric",
  "target_code": "mq_ecom_refund_rate",
  "kind": "update",
  "payload": {
    "name": "复购率",
    "definition": "复购用户数 / 下单用户数"
  },
  "author": "<reviewer_label>",
  "rationale": "基于素材池#12 修订复购率口径",
  "model_name": "gpt-5"
}
→ 200 {
  "proposal_id": 156,
  "revision_id": 201,
  "material_status": "consumed",
  "consume_count": 1
}
```

该接口内部复用 ChangeProposal + Revision 流程，只负责生成待审核提案并把素材标记为已消费；后续 apply / reject 仍由运营在后台完成。

### 素材池归档 / 恢复
```
POST /admin/api/v1/feedback-materials/{id}/archive
Body: {"reviewer": "<label>", "reason": "<可选>"}

POST /admin/api/v1/feedback-materials/{id}/restore
```

## 三、不要调的写接口

| 接口 | 为什么不调 |
|---|---|
| `POST/PATCH/DELETE /metrics`、`/methods`、`/sql-templates`、`/system-prompts`、`/workflows` | 绕过提案审核，违反红线 |
| `PATCH /tables/{name}` | 直接改 `tables_meta` 是运营手工通道；agent 想新建或更新表元数据，一律走 `target_kind=table_doc` 的 ChangeProposal——payload 里 `schema_name` / `columns_json` 用 `GET /_introspect/duckdb/tables/{name}` 拉到的结果填充；行不存在时 apply 会按 payload 直接 INSERT |
| `POST /role-packs/{code}/versions`（直调） | 角色包 compose 直 endpoint 不调；走提案池路径——`target_kind=role_pack_version` 的 ChangeProposal apply 后落 RolePackVersion draft |
| `POST /role-packs/{code}/versions/{version}/release` | 同上，发布是签字动作 |
| `POST /change-proposals/{id}/apply` 或 `/reject` | 签字动作只能人工 |
| `POST /tokens` 及其下属 | token 管理不在本 skill 范围 |
| `POST /system-agents` / `PATCH /system-agents/{id}` | 全局 agent 直接 CRUD 绕过提案审核；新版本必须走 `target_kind=system_agent` 的 ChangeProposal |
| `POST /system-agents/{id}/release` / `POST /system-agents/{id}/archive` | release / archive 是上线签字动作，永远由运营手工执行；提案 apply 后只产 draft，技能不代劳 |

## 四、常见错误码

| code | http | 含义 | 处置 |
|---|---|---|---|
| `CP_NOT_FOUND` | 404 | proposal 不存在 | 让用户先 `vangogh_admin proposal list` 确认 id |
| `CP_BAD_KIND` | 422 | target_kind 不支持 | 限定为 metric/method/sql_template/system_prompt/workflow/table_doc/role_pack_version/system_agent |
| `CP_PAYLOAD_MISSING_FIELD` | 422 | payload 缺必填 | details.missing 列出缺哪些字段，补完重试 |
| `CP_RAW_CANDIDATE_NOT_APPLIABLE` | 422 | candidate revision 不可直接 apply | 提示用户先 add 一条 agent revision |
| `CP_TARGET_EXISTS` | 409 | new 但 code 已存在 | 询问改 update 还是换 code |
| `CP_TARGET_NOT_FOUND` | 404 | update 但 code 不存在 | 询问改 new 还是核对 code |
| `CP_PROPOSAL_CLOSED` | 409 | proposal 已 merged/rejected | 新开一个 proposal |
| `VALIDATION_ERROR` | 422 | pydantic 校验失败 | details.errors 里有 loc / msg，按提示补 |
| `FM_BAD_STATUS` | 422 | 素材池 status 不支持 | 限定 available / consumed / archived |
| `FM_NOT_FOUND` | 404 | 素材不存在 | 先 `material list` 确认 id |
| `FM_ARCHIVED` | 409 | 已归档素材不可创建提案 | 让运营确认是否 restore 后再消费 |
| `SYSTEM_AGENT_EXISTS` | 409 | system_agent 同 (name, version) 已存在 | 在提案 revision 里换一个 version 字符串重试 |
| `SCOPE_DENIED` | 403 | 目标影响域超出绑定角色包（绑定运营的角色域收敛） | details 含 `reason`（`participate`=目标与本角色无关 / `land`=apply、直写会波及其他角色 / `global_asset`=system_agent 或全局提示词 / `not_owner`=无归属提案不是你创建、也不来自本角色素材 / `role_pack_action`=角色包上未下放的动作 / `acl_expand`=新版本表范围超出当前已发布版本，details 另含 `added_tables`、`opened_columns`、`changed_row_filters`）、`hint`（处置说明）与 `affected_role_packs` 列表。**不要重试或换令牌绕过**：`participate` → 与用户确认目标归属是否搞错；`land` / `not_owner` → 提案保留，告知用户移交全量视角运营 apply；`global_asset` / `role_pack_action` → 整理诉求移交全量运营；`acl_expand` → 能不扩就按现有 `table_acl` 重提修订，确需扩大则移交全量运营 apply 并发布 |
| `ROLE_PACK_NOT_FOUND` / `CP_NOT_FOUND` | 404 | 对象不存在；绑定角色运营查别的角色包、与本角色无关的提案也返回 404 | 绑定运营遇到时先核对 code / id 是否属于本角色，不要当成平台故障 |
| `403` / `401` | — | 令牌无效 / 过期 / 权限不足 | 检查 config.yaml 的 `admin.token`（或 `~/.vangogh/admin-token`）；令牌过期或被吊销时到后台重新签发，不要拿失效令牌反复重试 |

## 五、500 排查经验

裸 `500 {"text":"Internal Server Error"}` 不是可恢复的 payload 校验错误，处理顺序：

1. 先 `propose list --status draft,proposed`，确认失败请求有没有生成 proposal；不要继续盲试。
2. 如果 `metric` 能创建，但 `system_prompt` / `workflow` 创建 500，优先怀疑本地 dev DB 枚举或迁移漂移。
3. 检查后端数据库 `vangogh_change_proposals.target_kind` 是否包含 `system_prompt` 和 `workflow`；没有则需要运行迁移或修复 schema 后再重试。
4. 若排查过程中产生无 revision 的 draft proposal，最终汇总必须列明 id，并建议运营在后台忽略或手工处理。
