# vangogh 数据模型速查

只列与本 skill 相关的对象与字段；完整字段以后端实际响应为准。

## 一、内容资产（Content Assets）

六类资产，共同特征：`code` 唯一、`enabled` 开关、`content_hash` 用于检测引用过时。
**写入路径只走 ChangeProposal**——后台虽然暴露了 PATCH /metrics/{id} 等接口，但本 skill 不调用。

| target_kind | 字段（payload 形态） | 必填 | 主键属性 |
|---|---|---|---|
| `metric` | `code, name, definition, unit?, drilldown_dims?, description?` | `name, definition` | `code` |
| `method` | `code, name, description, script_example?, script_recommended_deps?, params_schema?` | `name, description` | `code` |
| `sql_template` | `code, name, sql, params_schema?, owner?, description?` | `name, sql` | `code` |
| `system_prompt` | `code, name, content, description?` | `name, content` | `code` |
| `workflow` | `code, name, workflow_md, contract?, description?` | `name, workflow_md` | `code` |
| `table_doc` | `table_name, description, schema_name?, sensitivity?, columns_json?` | `table_name, description` | `name`（=table_name） |
| `system_agent` | `name, version, content_md, change_summary?` | `name, version, content_md` | `name`（同 name 下 (name, version) 唯一） |
| `role_pack_meta` | `name?, description?` | 二者至少给一个 | `code`（角色包 code） |

注意：
- `table_doc` 用 `table_name` 而不是 `code`；表元数据**唯一**的结构性入库路径是：**agent / 运营调 `GET /_introspect/duckdb/tables/{name}` 拉 schema → 把 `schema` 填进 payload 的 `schema_name`、`columns` 填进 `columns_json` → `POST /change-proposals` 提交 `target_kind=table_doc, kind=new`（或 `kind=update`）提案 → 运营 apply**。apply 时 `tables_meta` 不存在该行会按 payload INSERT，存在则 UPDATE。`PATCH /tables/{name}` 仅留给运营手工补字段（中文名、敏感度等），不是 agent 的写入路径
- 创建 `kind=new` 提案时 payload **必须**提供 `schema_name`（用 `_introspect` 返回的 `schema` 字段即可）；缺失会被 apply 拒绝（`CP_PAYLOAD_INVALID`）
- `system_prompt` 与角色包**一对一硬绑定**：角色包 `code=ops_analyst` 自动派生 `ops_analyst__system_prompt`，运营改 system_prompt 内容时 target_code 永远是这串
- `drilldown_dims`、`params_schema`、`columns_json`、`contract` 都是 JSON 字段，传 list/dict 而不是字符串
- `system_agent` 与上面六类资产并不复用同一张表：它有独立的 `vangogh_system_agents`，生命周期是 `draft → active → archived`，同 name 同时只有 1 条 active。`target_kind=system_agent` 的提案 apply 后只会落 draft，不会自动 release——release/archive 仍由运营在后台 `/admin/system-agents/{id}` 手工完成
- `role_pack_meta` 只改 `role_packs` 表的 `name` / `description` 元数据字段，不影响任何 `role_pack_versions.manifest_json` 快照；apply 后客户端通过 `list_role_packs` 立即可见，但本地缓存的 `manifest_json["description"]` 仍需 compose 新版本才会刷新。**只支持 `kind=update`**；新建角色包仍写 `POST /role-packs`，不进提案池。常用于"改路由摘要文案"这类无业务副作用的元数据微调
- **`workflow.contract` 的标准引用键**：工作流依赖哪些方法 / 指标，用 code 数组写在 `contract.depends_on_methods: ["mth_*", ...]` 与 `contract.depends_on_metrics: ["mq_*", ...]`。平台只认这两个键做校验与反查（资产全景的「依赖」边、方法 / 指标详情的「被工作流依赖」、停用确认提示都基于它）；`required_methods` / `route_rule` 等其他键是写给 LLM 的，平台不解析，可保留
  - 值必须是非空 code 字符串数组，形状不对 add_revision / apply 直接 422（`CONTRACT_REF_BAD_SHAPE`）
  - code 不存在或已停用 → 不拦截，add_revision / apply 响应里带 `warnings`（`CONTRACT_REF_NOT_FOUND` / `CONTRACT_REF_DISABLED`），**看到 warnings 要修正后再提**
  - 依赖的方法 / 指标须一起编入引用该工作流的角色包（`method_codes` / `metric_codes`）；漏编时 compose 响应带 `COMPOSE_REF_NOT_IN_PACK` 告警
  - 正文 `workflow_md` 里提到的 code 只算"提及"，不等于依赖声明；新建 / 改写工作流时把真正依赖的 code 同步写进这两个键。改 contract 会改 content_hash，相关角色包需重新 compose
- `metric` / `sql_template` / `system_prompt` / `workflow` 的 `description` 是非语义元信息（仅供 agent prompt 与运营盘点展示），**编辑后 content_hash 不变、不会触发 role_pack stale 提示**；旧 manifest 里冻结的 description 要等到角色包下次 compose 才刷新。`method.description` 例外——它是 method 的必填语义内容，入 hash，编辑会照常触发 stale。`table_doc.description` 同理也是必填语义内容

## 二、角色包（RolePack & RolePackVersion）

| 实体 | 关键字段 |
|---|---|
| RolePack | `id, code, name, description, current_version, status (draft/active/archived)` |
| RolePackVersion | `version, status (draft/released), checksum, change_summary, manifest_json, ever_released_at, released_at` |

- 一个 RolePack 同时只能有一条 released 版本；release 新版本时旧版本自动回落 draft
- ⚠️ **`released` 只是 `RolePackVersion.status` 的取值，RolePack 上没有这个状态**。
  RolePack 侧对应的是 `active`（release 时与 `current_version` 由同一个事务一起写）。
  判断"这个包发布了没"看 **`current_version` 是否非空**，别去比 `status == "released"`
  ——那个条件恒为假（DB 枚举根本存不进），会得到一个看起来像数据的常量 0。
- `manifest_json` 是 compose 时拼出来的快照，包含资产的 content_hash；资产更新后通过比对快照能识别"过时引用"
- **version compose 走提案池**：发 `POST /change-proposals` with `target_kind=role_pack_version`，payload 形态见下方 `ComposeVersionReq`；apply 后落 RolePackVersion draft
- **release / pin / assignment 不走提案池**——它们是签字/编排动作不是内容变更，仍由运营在后台 UI 完成
- 直调 `POST /role-packs/{code}/versions` endpoint 是红线（本 skill 不调）；compose 必须走提案池路径

### `ComposeVersionReq`（`target_kind=role_pack_version` 的 payload 字段集）

```python
class ComposeVersionReq(BaseModel):
    # extra="forbid"：未知字段一律报 422
    version: str                                # 必填，强制日期版本 "YYYY.MM.DD.N"，例 "2026.06.05.1"；禁用 "0.1.0" 这类语义化版本
    system_prompt_code: str                     # 必填，通常 = "<role_code>__system_prompt"
    sql_template_codes: list[str] = []          # 资产 code 列表
    workflow_codes: list[str] = []
    metric_codes: list[str] = []
    method_codes: list[str] = []
    table_acl: list[TableAclEntry] = []         # 表访问 ACL，非简单 code 列表！
    change_summary: str | None = None
```

`TableAclEntry` 字段：

```python
class TableAclEntry(BaseModel):
    table_name: str                             # 必填，对应 table_doc 主键
    denied_columns: list[str] = []              # 推荐写法：要禁查的列名（不带 !）
    allowed_columns: list[str] = []             # 存储字段，黑名单语义；见下
    row_filter_sql: str | None = None           # 可选，行级过滤 SQL where 子句
```

**列权限是黑名单，字段名与语义相反（历史包袱，务必读完这段）**

授权某张表即默认可查它的**全部列**。`allowed_columns` 里只有 `"!列名"` 形式的条目才表示
禁查；普通列名、`"*"`、空列表**都不构成任何限制**。2026-05 从白名单翻转过来时复用了原字段
以免 DB 迁移，名字就留下了这个坑。

- ✅ 推荐：`{"table_name": "t", "denied_columns": ["id_card", "phone"]}`
- ✅ 等价：`{"table_name": "t", "allowed_columns": ["!id_card", "!phone"]}`
- ⚠️ **会被静默剥离**：`{"table_name": "t", "allowed_columns": ["dt", "term"]}`
  —— 写正向列清单不会收窄任何权限，平台会把这类条目剥掉，入库后你会看到
  `allowed_columns: []`。曾有角色这样填了 205 个列，实际是零防护。
  提案 diff 里看到它变成 `[]`，就说明这条 ACL 实际没限制任何列。

禁列由网关的**受限表重写**强制执行：查询里对该表的每个引用都会被替换成
`(SELECT <除禁列外的全部列> FROM t WHERE 行过滤) AS 原别名`，禁列在那个作用域里根本不存在，
JOIN / 子查询 / UNION 一律取不到。本地业务库（MySQL）的列清单取自 `tables_meta.columns_json`——
**配了禁列的表必须先登记列结构**，否则该表查询会被拒绝（fail-closed）；DuckDB 方言的远程源用
`SELECT * EXCLUDE (禁列)`。

**重点**：版本 manifest 里绑定 table 的字段名是 `table_acl`，**不是** 简单的 `table_codes` /
`table_names`。注意两个"空数组"含义完全不同：`allowed_columns: []` = 该表**全列可查**；
`table_acl: []` 才是该角色无任何表访问权限。

### 各 `target_kind` 的 payload 字段集（与后端 `AddRevisionReq` docstring 同步）

| target_kind | payload 字段 | 必填 | 备注 |
|---|---|---|---|
| `metric` | `code?, name, definition, unit?, drilldown_dims?, description?` | `name, definition` | `code` 在 kind=new 时必填；`description` ≤ 512 字符，运营盘点/agent prompt 注入用 |
| `method` | `code?, name, description, script_example?, script_recommended_deps?, params_schema?` | `name, description` | 同上；`params_schema` 形态同 `sql_template.params_schema`，配 `script_example` 一起用，被客户端 invoker 解析后注入 `params` 字典执行 |
| `sql_template` | `code?, name, sql, params_schema?, owner?, description?` | `name, sql` | 同上；`description` ≤ 512 字符，写进 manifest.sql_templates[].description |
| `table_doc` | `table_name, description, schema_name?, sensitivity?, columns_json?` | `table_name, description` | 主键用 `table_name`；`kind=new` 必填 `schema_name`；agent 走 `_introspect → propose`，apply 时 upsert |
| `system_prompt` | `code?, name, content, description?` | `name, content` | 同上；`description` ≤ 512 字符 |
| `workflow` | `code?, name, workflow_md, contract?, description?` | `name, workflow_md` | 同上；`description` ≤ 512 字符，写进 manifest.workflows[].description |
| `role_pack_version` | `ComposeVersionReq` 字段集（见上） | `version, system_prompt_code` | extra=forbid |
| `role_pack_meta` | `name?, description?` | 二者至少给一个 | extra=forbid；只支持 `kind=update`；apply 走 `patch_role_pack_meta` 改 role_packs 行，不动 manifest 快照 |
| `system_agent` | `name, version, content_md, change_summary?` | `name, version, content_md` | apply 仅落 draft；release 仍手工 |

> 来源：后端 `src/vangogh/admin/schemas.py` 的 `ComposeVersionReq` / `AddRevisionReq` docstring。本文档与代码保持同步；schema 变更时需同步更新。

## 三、提案池（ChangeProposal & Revision）

```
ChangeProposal
  id, source_feedback, source_material_id, target_kind, target_code, kind (new|update),
  summary, base_payload, status (draft|proposed|merged|rejected),
  selected_revision_id, reviewer, merged_at

ChangeProposalRevision
  id, proposal_id, source (candidate|agent|human),
  author, payload, rationale, model_name, created_at
```

状态机：
```
draft   ──add_revision──▶ proposed ──apply──▶ merged
                                  └──reject──▶ rejected
```

- `kind=new` 时不能有同 code 的已存在资产；`kind=update` 时必须存在
- `source=candidate` 的 revision 是反馈候选的原始数据（历史链路或人工物化场景），**不能直接 apply**——必须再 add 一条 source=agent 或 human 的 revision 把字段补齐
- `source_material_id` 表示提案来自素材池；通过 `material propose` 创建时会自动写入并把素材标记为 consumed
- `apply` 只能由运营在后台做（本 skill 不调）

## 四、反馈池（Feedback）与素材池（FeedbackMaterial）

```
Feedback
  id, batch_id (idempotency), token_hash, user_label, role_pack_id,
  candidates_json (list), status (new|accepted|rejected), assignee

FeedbackMaterial
  id, source_feedback_id, batch_id, role_pack_id,
  candidates_json (list), status (available|consumed|archived),
  consume_count, last_consumed_at, last_proposal_id,
  archived_by, archived_reason, archived_at
```

每条 `candidates_json` 元素的格式：

```yaml
id: C1                          # 本 batch 内唯一
category: sql_template          # metric | sql_template | method | table_doc
target_file: <文件名或路径>      # 用于推导 target_code（取 basename 去后缀）
summary: <一句话变更说明>
change_type: add | modify | remove
diff_or_new: <diff 文本或完整新内容>
risk: <潜在风险/影响>
user_confirmed: false
```

- gateway 侧 `_FEEDBACK_CATEGORIES` 限制为 4 类（metric / sql_template / method / table_doc）
- 后台 accept feedback 后只创建 / 复用一条 FeedbackMaterial，不直接创建 ChangeProposal
- `available` 表示默认待消费；`consumed` 表示已有提案使用过但仍可继续拉取；`archived` 默认不拉取且不可创建提案
- 从素材池生成提案时走 `POST /feedback-materials/{id}/propose`，成功后 `consume_count += 1`、`last_proposal_id` 指向新 proposal
- 想给 system_prompt / workflow 提建议**不要塞进 feedback**——直接走 `POST /change-proposals` 直建

## 五、全局 Agent（SystemAgent，如 data-collector）

```
SystemAgent
  id, name, version, content_md, checksum,
  status (draft|active|archived), change_summary, updated_by
```

- 一个 `name` 同时只允许 1 条 active；发布 draft 时旧 active 自动归档
- 本 skill 不主动操作 SystemAgent——它有独立的 UI 流程；除非用户明确要"改 data-collector 提示词"
