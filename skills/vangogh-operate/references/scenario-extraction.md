# 资料萃取 → 提案

## 触发情形

用户贴出一份岗位资料（SOP、SQL 文件、wiki 链接、岗位手册、口径说明文档），说类似：
- "把这份运营 SOP 录入到平台"
- "新角色'用户增长分析师'要哪些资产，从这里萃一下"
- "这几个 SQL 是常用查询，加到 SQL 模板库"
- "这是新的指标口径，更新一下"

## 整体流程

```
┌─ Step 0 ─┐  ┌─ Step 1 ─┐  ┌─ Step 2 ─┐  ┌─ Step 2.5 ─┐  ┌─ Step 3 ─┐  ┌─ Step 4 ──┐  ┌─ Step 5 ─┐
│ 角色澄清 │→ │ 读资料 + │→ │ 现状对齐 │→ │ 跨角色影响  │→ │ 列候选， │→ │ 直建        │→ │ 汇总给   │
│ (必前置) │  │ 拆解归类 │  │（避免重复）│ │ 评估(共享)  │  │ 让用户   │  │ proposal +  │  │ 用户去   │
│          │  │          │  │           │ │             │  │ 勾选     │  │ add revision│  │ 后台审核 │
└──────────┘  └──────────┘  └──────────┘  └─────────────┘  └──────────┘  └─────────────┘  └──────────┘
```

## Step 0 · 角色澄清（硬性前置）

**触发**：用户给出一份文档 / SOP / 链接 / 代码片段，希望"录入 / 入库 / 加进平台 / 做成角色"。

**先看角色域**：若 `whoami`（见 SKILL.md 第二步）显示 `bound_role_pack` 非空，本会话操作者是绑定角色运营——**归属默认即绑定角色包**，不必追问第 1 问；仅当用户明确说"这份资料要跨角色共用 / 是给别的角色的"时才继续问清目标角色，并提醒：跨角色的 update 提案可以创建，但最终 apply 会被 `SCOPE_DENIED` 拦、需移交全量视角运营。`whoami` 无绑定（全量视角）时保持下面的硬性追问。

**在调任何 inventory / propose 接口之前，先一次性问清三件事**：

1. **这份资料属于哪个 `role_code`？**
   - 直接让用户给出 `role_code`；如果用户不确定，告诉他到后台 `/admin/role-packs` 看一眼现有列表再回来——本步骤本身**不调** inventory（red line：未澄清前不调任何接口）
   - 若是新角色 → 提示用户先到后台 `/admin/role-packs` 新建 RolePack 拿到 `role_code` 再回来，否则 `system_prompt` 无处挂载
2. **是否跨角色共用？**
   - 仅该角色私有 → 后续 `system_prompt` 用 `<role_code>__system_prompt`；通用资产仍可共享，但用户要明确说"暂只给这个角色用"
   - 跨多个角色共用 → 让用户列出预期共享的所有 `role_code`，并明确这份资料里的"风格/口径"部分不抽取为 system_prompt（否则会硬绑到错的角色）
3. **资料里是否包含"角色风格 / 口径偏好"段落？**
   - 包含 → 该段抽成 `<role_code>__system_prompt`（必定是角色私有）
   - 不包含 → 跳过 system_prompt 抽取，只抽 metric / sql_template / method / workflow / table_doc

**未得到答案前的硬约束**：
- 不要调用任何 `inventory` / `propose` / `material` 子命令
- 不要列候选清单，不要拆解归类
- 不要从文档标题、文件名或既有提案池"猜"role_code（`whoami` 的绑定角色不算猜——那是平台记录的正式归属）
- 用户答了"不知道"或"你看着办" → 仍然不要猜。把当前角色包列表贴给他，让他指一个；都不合适就让他先建 RolePack。

**最常见的两类陷阱**：
- 只给了文档没说角色 → 不要默认归到"最近一次操作的角色"或"看名字最像的角色"，这是误挂 system_prompt 的头号原因
- 文档明显是公司级通用资料（"全公司 SQL 模板集合"、"通用指标手册"）→ 让用户列出预期共享的所有 role_code，落库时 system_prompt 部分一律不抽

## Step 1 · 拆解归类

把资料读完后，按 `data-model.md` 六类资产归类。**一份资料可能产出多类资产**——例如一份"用户增长分析师"岗位 SOP 通常包含：
- 1 个 `system_prompt`（岗位角色描述、口径偏好、回答风格）
- 几个 `metric`（GMV、新增用户、留存等的本地化口径）
- 几个 `sql_template`（常用查询）
- 1-2 个 `workflow`（典型分析路径，如"渠道归因分析步骤"）
- 0-N 个 `method`（方法论：A/B 测试 SOP、漏斗分析步骤）

**code 命名规则**（参考已有资产风格，先用 `inventory list` 看一眼现状再定）：
- snake_case
- 指标：`mq_<业务>_<度量>`（如 `mq_revenue`, `mq_new_user_7d_retention`）
- SQL 模板：`sql_<业务>_<动作>`（如 `sql_revenue_by_channel`）
- 方法论：`mth_<分析类别>`（如 `mth_funnel`, `mth_ab_test`）
- 工作流：`wf_<场景>`（如 `wf_growth_attribution`）
- 系统提示词：若与已有角色包绑定，**必须**用 `<role_code>__system_prompt`；新角色则 code 留空让用户先在后台新建 RolePack（会自动派生 system_prompt code）

> ⚠️ 这里的 `<role_code>` **必须来自 Step 0 用户答复**，禁止从文档标题、文件名、目录结构猜——猜错会把 system_prompt 硬绑到错的角色包，事后无法低成本回滚（角色包绑定是一对一硬绑定）。

## Step 2 · 现状对齐

**在创建提案前必须先 inventory**，避免重复造轮子：

```bash
python3 -m scripts.vangogh_admin inventory overview
python3 -m scripts.vangogh_admin inventory list metric --search <关键词>
python3 -m scripts.vangogh_admin inventory list sql_template --search <关键词>
python3 -m scripts.vangogh_admin propose list --status draft,proposed
```

**candidate 含 `table_doc` 时**：先用 introspect 接口拉 schema 再拼 payload，**不要凭 SQL 里出现的字段猜测 columns_json**（客户端真实问答场景远超已知 SQL）：

```bash
# 业务库 schema 只读探查；不落库；payload 里 columns_json 字段就用它的输出
python3 -m scripts.vangogh_admin inventory introspect <table_name>
```

返回结构：`{name, schema, columns: [...], source: "duckdb"}`，把 `schema` 填进 payload 的 `schema_name`、`columns` 填进 `columns_json` 即可。新表入库**唯一**路径就是 `inventory introspect → propose new --target-kind table_doc`；apply 时若 `tables_meta` 中不存在该行会按 payload 直接 INSERT。

> ⚠️ **`/_introspect/duckdb/tables/<t>` 只反射 information_schema，丢弃 `COMMENT ON COLUMN`**。这意味着直接拿 `inventory introspect` 的 columns 拼 payload，`cn_name` 会全部是空字符串——对后续 ACL / 自然语言问答完全是降级。注解的权威来源是 `duckdb_columns().comment`，必须经由 ad-hoc 只读 SQL 兜底拉取（见下方"注解补全"小节）。

`propose new` 已经内建 table_doc 便利参数，最省事的姿势：

```bash
# --auto-fetch-columns 会做两件事：
#   1) 调 /_introspect 拉 columns_json + schema_name
#   2) 同时调 /_introspect/duckdb/query 拉 duckdb_columns().comment 合并到 cn_name
# 任何一步失败都会给出 stderr 警告但不中断
python3 -m scripts.vangogh_admin propose new \
  --target-kind table_doc \
  --kind new \
  --table fact_order \
  --description "订单事实表，每行一笔订单" \
  --auto-fetch-columns \
  --summary "新增 fact_order 表元数据" \
  --rationale "源自 OPS 岗位 SOP 第 3 章"
```

**注解补全细则：**
- `--auto-fetch-columns` 默认合并注解；只有在 token 缺 `business_db.read.duckdb.query` 权限、或注解本来就要审核兜底时才加 `--skip-comment-fetch`
- 约定列 `dt` / `pt` / `ds` / `etl_date` 等通常在 DuckDB 里**没有 COMMENT**，agent 端不要凭名字猜含义；payload 里这些列 `cn_name` 留空，审核时由 reviewer 手补（也可在 apply 前用 `propose add-revision` 单独补一条 patch revision）
- 候选 payload 是手贴 columns_json（`--columns-json @file.json`）而不是 `--auto-fetch-columns` 时，需要自己跑一遍：

```bash
python3 -m scripts.vangogh_admin inventory query \
  --sql "SELECT column_name, comment FROM duckdb_columns() WHERE table_name = '<t>'" \
  --limit 1000
```

把结果合并到 `columns_json[*].cn_name` 后再 `propose new`。

如果不希望由 CLI 触发 introspect（例如 schema 已知、agent 想完整控制 payload），手动写：

```bash
python3 -m scripts.vangogh_admin propose new \
  --target-kind table_doc \
  --kind new \
  --table dim_user \
  --description "..." \
  --schema-name main \
  --columns-json @columns.json
```

`kind=new` 提案 payload **必须**带 `schema_name`，否则 apply 会 400 (`CP_PAYLOAD_INVALID`)。`kind=update` 改字段时不要求 `schema_name`，后端会自动从既有行取 base_payload。

匹配到既有资产时：
- 字段差异 → 准备 `kind=update`，把现有 payload 当作 base（后端会自动填 base_payload）
- 完全重复 → 跳过，告诉用户"已有 X，无需新增"
- 名字像但口径不同 → 询问用户"是同一个但口径要更新，还是要新建另一个 code"——**不要自作主张**

如果是为新角色萃取系统提示词，必须额外检查：

```bash
python3 -m scripts.vangogh_admin inventory role-pack <role_code>
python3 -m scripts.vangogh_admin inventory detail system_prompt <role_code>__system_prompt
```

角色包存在但 system_prompt 内容为空时，候选应为 `kind=update`，而不是 `new`。

## Step 2.5 · 跨角色影响评估（共享资产必走）

只要候选里出现 `kind=update` 且 `target_kind ∈ {metric, method, sql_template, table_doc, workflow}`，或 `target_kind=system_prompt` 但 `target_code` 不是 `<role_code>__system_prompt` 形态——**这就是共享资产，必须先评估**：

```bash
# 拉资产被谁引用（references 字段列出角色包版本）
python3 -m scripts.vangogh_admin inventory detail <kind> <code>

# 对每个受影响 role_code 做一次轻量复核，看 manifest 里依赖了该资产的哪部分
python3 -m scripts.vangogh_admin inventory role-pack <role_code>
```

把结论写成"影响评估表"贴回给用户（每条共享资产候选一张）：

```
共享资产候选：metric mq_revenue (update)
变更摘要：单位由"元"→"万元"

| 受影响角色      | 现状用法                 | 本次变更影响          | 风险                   | 建议                          |
|----------------|--------------------------|----------------------|------------------------|-------------------------------|
| ops_analyst    | 用于月度营收口径          | 量纲变化              | 历史报表数值落差 1e4    | 需同步更新 mth_revenue_report |
| growth_analyst | 仅在某 workflow 中引用    | 显示文案变化          | 低                     | 无需协同                      |
| member_ops     | 未引用                    | 无                    | 无                     | 无                            |
```

**评估完必须显式做三选一决策**——不允许"模糊带过"：

1. **统一升级**：所有受影响角色都能接受该变更 → 直接 `kind=update`，summary 注明"已覆盖所有引用方"；提案落库后 `affected_role_packs` 列出所有 role_pack code
2. **角色私有化**：变更只在发起方角色合理，对其它角色是 regression →
   - **不要**改共享资产
   - 改为 `<role_code>__system_prompt` 的 `kind=update`（在 system_prompt 内容里写"本角色对 mq_revenue 默认使用万元口径"覆盖默认值）
   - 或新建一条 role 专属资产，code 带 role 前缀（如 `mq_revenue_ops_万元`），并标注 `owner=<role_code>`
3. **协同提案**：必须多个资产联动升级才不破坏其它角色 → 在 Step 3 候选清单里**一次性**列出协同集合（如 `metric update` + `method update` + `workflow update`），summary 互相 `@proposal#id` 引用，让 reviewer 一起 apply

**没有 `references` 或 references 为空** → 仍要在影响表里显式写一行 `none`，证明你查过；不要省略本步。

决策结果带回 Step 3 候选清单，用户勾选时能看到影响表。

## Step 2.6 · SQL 规范化（含 SQL 字段的候选必走）

只要候选 payload 里出现 SQL 字段（典型场景：`metric.sql` / `sql_template.sql` / `table_doc.sql_examples` / `workflow` / `method` 内嵌的 SQL 片段），落库前必须按 `references/sql-normalization.md` 做规范化：

1. **删除 `src_db.` 库前缀**：`src_db.xxxx_table` → `xxxx_table`
2. **mysql 表名 → DuckDB 表名替换**（已知映射见 `sql-normalization.md`；不在表里的先问用户，不要照原文落库）
3. **mysql / hive 方言改写为 DuckDB 兼容语法**（日期函数、`LIMIT m,n`、反引号标识符、`LATERAL VIEW`、`IFNULL/NVL` 等）

未走完 SQL 规范化的候选**不要进入 Step 4**——产出的 sql_template / metric.sql 会在客户端运行时直接报 `Catalog Error` 或 `Parser Error`，污染提案池。规范化后在 rationale 里显式写"SQL 已按 references/sql-normalization.md 规范化"便于 reviewer 复核。

候选 ≥ 3 条时，**先列清单让用户勾**：

```
我从这份资料萃取出 6 条候选，请选要落到提案池的：

[ ] C1  metric mq_growth_dau  (new)
        新增 DAU 指标，定义=活跃用户去重数；单位=人
        risk: 无；与现有 mq_user_active 命名相近，确认非同一指标
[ ] C2  sql_template sql_growth_funnel  (new)
        新增增长漏斗 SQL 模板，参数 start/end/channel
        risk: 涉及 dwd_user_event 大表，全量扫描需限定 dt 范围
[ ] C3  system_prompt growth_analyst__system_prompt  (update)
        更新增长分析师系统提示，明确口径偏好与回答风格
        diff: 增加"渠道默认按 source_id 而非 utm_source"段落
...

默认全不选；告诉我要哪些，或回复"全选"。
```

## Step 4 · 直建 proposal + add revision

确认列表后，每条做两步：

```bash
# 直建 proposal（拿到 proposal_id）
python3 -m scripts.vangogh_admin propose create \
  --kind new \
  --target-kind metric \
  --target-code mq_growth_dau \
  --summary "新增 DAU 指标"

# 立即附 agent revision 填字段
python3 -m scripts.vangogh_admin propose add-revision <proposal_id> \
  --payload '{"code":"mq_growth_dau","name":"日活用户数","definition":"...","unit":"人"}' \
  --rationale "源自《增长分析师岗位 SOP》第 2 章"
```

或者一步合并（脚本封装）：
```bash
python3 -m scripts.vangogh_admin propose new \
  --target-kind metric \
  --kind new \
  --payload @candidates/c1.json \
  --summary "..." \
  --rationale "..."
```

`kind=update` 默认由后端自动填 `base_payload`。如果后端在自动取 base 时异常，可先用 `inventory detail` 保存当前资产快照，再显式传入：

```bash
python3 -m scripts.vangogh_admin propose new \
  --target-kind system_prompt \
  --target-code ops_analyst__system_prompt \
  --kind update \
  --base-payload @base_payload.json \
  --payload @revision_payload.json \
  --summary "更新系统提示词" \
  --rationale "源自岗位 SOP 萃取"
```

### 全局 agent（system_agent）

如果用户给的是一段"全局 agent 的内容"（最典型是 `data-collector` 的 SKILL/system 提示词更新），路径独立于六类资产：

```bash
# 先盘当前状态：拿到同 name 的 active 版本号，决定 kind=new 还是 update
python3 -m scripts.vangogh_admin inventory system-agents --name data-collector --status all --group
python3 -m scripts.vangogh_admin propose list --target-kind system_agent --status draft,proposed

# 直建 proposal + 一步附 revision
python3 -m scripts.vangogh_admin propose new \
  --target-kind system_agent \
  --target-code data-collector \
  --kind update \
  --payload '{"name":"data-collector","version":"0.4.0","content_md":"...","change_summary":"加入异议拆解段落"}' \
  --summary "升级 data-collector 0.4.0" \
  --rationale "来源：本周 review 会议"
```

规则与红线：
- `target_code` 用 `name`（如 `data-collector`），`payload.name` 必须与之一致，否则 422
- `payload.version` 必须是新值；同 name 下 `(name, version)` 已存在会 409，让 reviewer 改号
- `kind=new` 仅当同 name 下**没有 active 版本**；已有 active 必须 `kind=update`
- **apply 只会落 draft**，不会自动 release。汇总里务必明确告诉运营："请到后台 `/admin/system-agents/{id}` 手动 release 才会生效"
- payload 不传 status；release / archive 永远走原 `/system-agents/{id}/release|archive` 路由，技能不代劳

### 角色包版本草拟（role_pack_version）

如果用户要"为角色包升一个新版本"或"把刚 apply 的资产组装成新草稿"，路径如下——**走提案池，不直调 compose endpoint**：

```bash
# 拼 ComposeVersionReq payload；字段集见 data-model.md §二
python3 -m scripts.vangogh_admin propose new \
  --target-kind role_pack_version \
  --target-code ecom-ba-analyst \
  --kind new \
  --payload @candidates/rpv_ecom_2026.06.05.1.json \
  --summary "新增 ecom-ba-analyst 角色包 v2026.06.05.1 草稿版本" \
  --rationale "依赖资产提案 #N1..Nk apply 后由本提案 apply 拼 manifest"
```

**版本号约定（强制）**：`role_pack_version` 的 `version` 字段必须采用日期类版本号 `YYYY.MM.DD.N`（例 `2026.06.05.1`），其中 `N` 是当天的序号，从 `1` 起按发版顺序递增。**禁止** 使用语义化版本号（如 `0.1.0` / `1.2.3` / `v1.0`）——角色包是内容快照而非语义化软件包，日期版本号能直观反映"哪天的快照"。命名候选 payload 文件时同步使用 `rpv_<role>_<YYYY.MM.DD.N>.json`。

`ComposeVersionReq` payload 形态（`extra=forbid`，未知字段一律 422）：

```json
{
  "version": "2026.06.05.1",
  "system_prompt_code": "ecom-ba-analyst__system_prompt",
  "sql_template_codes": ["sql_ecom_gmv_tracking_channel", "sql_ecom_gmv_tracking_category"],
  "workflow_codes": [],
  "metric_codes": [],
  "method_codes": ["mth_ecom_business_scan"],
  "table_acl": [
    {
      "table_name": "dwd_order_detail",
      "denied_columns": [],
      "row_filter_sql": null
    }
  ],
  "change_summary": "2026.06.05.1 初版：写入精简版 system_prompt + 经营扫描方法卡 + 双视角 GMV 追标 SQL"
}
```

**重点**：表绑定字段是 `table_acl: list[TableAclEntry]`，**不是** 简单 `table_codes` / `table_names`。
每条 entry 是 `{table_name, denied_columns?, row_filter_sql?}`。

**列权限是黑名单**：授权某表即默认可查全部列，`denied_columns` 里写要禁的列名（详见
`data-model.md` 的 `TableAclEntry` 一节）。不要写正向列清单——它不收窄任何权限，平台会把
这类条目剥掉，你会在入库结果里看到 `allowed_columns: []`。上例 `denied_columns: []`
表示该表全列可查。

注意两个"空数组"含义相反：`denied_columns: []` = 全列可查；`table_acl: []` 才是无表权限。

规则与红线：
- `target_code` 必须是已存在的 RolePack code（必须先在后台 `POST /role-packs` 建好 RolePack；本 skill 不调）
- `version` 必须是新值；同 `(role_pack, version)` 已存在会 409
- `version` 格式强制日期类 `YYYY.MM.DD.N`（例 `2026.06.05.1`，`N` 为当天序号）；**禁止** `0.1.0` / `1.2.3` 这种语义化版本号
- 各 `<kind>_codes` / `table_acl[].table_name` 必须是已 active 的资产 code / 表名；如果资产还在 `proposed/draft`，**先安排资产提案 apply** 再发版本提案（否则 apply 时 manifest 拼装会失败）
- `system_prompt_code` 通常 = `<role_code>__system_prompt`（角色私有）
- 直调 `POST /role-packs/{code}/versions` endpoint 仍是红线；release / pin 永远手工

### 角色包元数据（role_pack_meta）

如果用户要"改某个角色包的 description（路由摘要文案）"或"重命名某角色"，路径如下——只改 `role_packs` 表元数据，不动 manifest 快照：

```bash
# 单行 description
python3 -m scripts.vangogh_admin propose new \
  --target-kind role_pack_meta \
  --target-code ecom-ops-analyst \
  --kind update \
  --description "电商经营诊断与归因分析师……" \
  --summary "刷新 ecom-ops-analyst 路由摘要" \
  --rationale "源自前置意图路由设计；当前 description 为空导致路由信号弱"

# 多行 description 从文件读
python3 -m scripts.vangogh_admin propose new \
  --target-kind role_pack_meta \
  --target-code ecom-eda-bot \
  --kind update \
  --description-file ./candidates/ecom_eda_bot_routing_summary.md \
  --summary "刷新 ecom-eda-bot 路由摘要"

# 仅改显示名
python3 -m scripts.vangogh_admin propose new \
  --target-kind role_pack_meta \
  --target-code ecom-ops-analyst \
  --kind update \
  --name "电商经营分析师" \
  --summary "改显示名"
```

规则与红线：
- 只支持 `kind=update`；新建角色包仍走 `POST /role-packs`（不属于本 skill 写动作）
- payload 仅接受 `name` / `description` 两个字段，至少给一个；多传字段会 422
- apply 后客户端通过 `list_role_packs` **立即**可见；但本地缓存的 `manifest_json["description"]` 仍是旧值，要让缓存 description 也对齐得 compose 新 `role_pack_version` 并 release
- 这类提案不涉及 manifest 资产 hash 校验，无需先 apply 其它依赖

## Step 5 · 汇总输出

给用户最终一份汇总：

```
## 萃取结果

来源：<资料文件名 / 摘要>
落库：6 个提案，全部已 proposed 状态，等待运营审核合并

| proposal_id | target_kind | target_code | kind | affected_role_packs | 一句话摘要 |
|---|---|---|---|---|---|
| 142 | metric | mq_growth_dau | new | none (新资产) | 新增 DAU 指标 |
| 143 | sql_template | sql_growth_funnel | new | none (新资产) | 增长漏斗 SQL 模板 |
| 144 | metric | mq_revenue | update | ops_analyst, growth_analyst | 单位统一为万元；已确认两角色都接受 |
| 145 | system_prompt | growth_analyst__system_prompt | update | growth_analyst (角色私有) | 更新增长分析师口径偏好 |
| ... |

跳过：
- 现有 sql_revenue_by_channel 已与候选 C5 字段一致，未新建
- 候选 C7 原本想统一升级 mq_user_active，影响评估发现 member_ops 角色重度依赖旧口径，改走"角色私有化"——已在 #145 的 system_prompt 里覆盖，未改共享资产

下一步：
- 后台 → 内容提案池筛 status=proposed，逐条 review → apply
- 涉及 system_prompt 的提案（#144）合并后需 compose 新角色包版本才能让 token 拉到（运营在后台 ComposeVersion 页操作）
```

## 易踩的坑

- **配置文件必须叫 `config.yaml`**：`config.yml` 不会被脚本读取。用户说"配好了"但脚本报缺失时，先 `ls -la` 检查文件名和 `chmod 600`，不要直接发起 API 调用。
- **SKILL_DIR 副本可能落后于 repo 版本**：`~/.claude/skills/vangogh-operate/scripts/vangogh_admin.py` 是装包时拷过去的快照；CLI 里没出现你预期的子命令时，先 `diff $REPO/skills/vangogh-operate/scripts/vangogh_admin.py ~/.claude/skills/vangogh-operate/scripts/vangogh_admin.py`，差则覆盖 SKILL_DIR 版本。**不要**因为 SKILL_DIR 缺命令就降级到 curl/绕开 CLI。
- **introspect 不带 `comment` 是 known limitation**：服务端反射只走 information_schema；任何依赖 cn_name 的下游（ACL / 自然语言问答 / 报告渲染）都需要 `duckdb_columns().comment` 兜底。`propose new --auto-fetch-columns` 已内建合并；约定列（dt/pt/ds/etl_date）通常无 COMMENT，留空交审核手补，不要凭名字猜。
- **system_prompt 与角色包硬绑定**：想新建一个新角色 → 必须先在后台 UI `POST /role-packs`（本 skill 不做）。提案池里只能改已存在角色的 system_prompt 内容
- **RolePack 存在不等于 system_prompt 有内容**：新角色常见状态是 system_prompt 资产已创建但 content 为空，此时应创建 `system_prompt/update/<role_code>__system_prompt` 提案。
- **table_doc 的 payload 用 `table_name` 不是 `code`**——其他五类都是 `code`
- **kind=new 时 payload 里要带 `code`**；kind=update 时 code 可省略，沿用 proposal.target_code
- 角色包重组分两段：(a) **草拟版本**走提案池（`target_kind=role_pack_version` ChangeProposal，见 §角色包版本草拟），agent 可代为发起；(b) **release / pin** 仍手工（运营在后台 ComposeVersion 页操作）。资产提案 apply 后只更新了 `content_hash`，需要新版本 apply + release 才能让 token 拉到新内容
- 候选超过 5 条建议**分批落**——每批 ≤ 5，方便审核
- payload 字段名严格 snake_case；`drilldown_dims` / `columns_json` 是 JSON 数组，不要传字符串
- **不要用空 proposal 探测接口**：排查 500 时优先看错误体、后台日志、schema/migration 状态和已有 draft/proposed；不要创建无 revision 的探测提案污染提案池。若已经产生，最终输出必须列明 proposal id 和处理建议。
- **裸 500 的常见原因**：本地 dev 库的 `change_proposals.target_kind` 枚举可能仍停在旧值，只允许 `metric/method/sql_template/table_doc`，导致 `system_prompt/workflow` 提案 500。此时停止批量写入，提示运营/开发运行迁移或修复 schema；修复后再继续。
