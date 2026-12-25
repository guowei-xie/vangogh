# 现状盘点

## 你要回答的问题

运营经常问几类问题，对应不同盘点姿势：

| 用户在问 | 实际想知道 |
|---|---|
| "现在有哪些指标 / 角色包" | 全量列表 + enabled 状态 |
| "某资产被谁引用了" | 反向依赖（用 `references` 字段） |
| "哪些资产被改过、但角色包没跟上" | `stale_ref_count > 0` 的资产 |
| "某角色包内容长什么样" | 取 manifest，列出 5 类资产 + table_acl |
| "提案池里堆了多少东西" | `GET /change-proposals?status=proposed` |
| "反馈池有什么没处理的" | `GET /feedback?status=new` |

## 推荐流程

1. **先做一次轻量全景**，避免一直追问用户：
   ```bash
   python -m scripts.vangogh_admin inventory overview
   ```
   会输出：六类资产数量 + 角色包全景 + 待审提案数 + 待处理反馈数 + 全局 agent（active + draft + 在审提案）。

   角色包全景字段（`role_packs`）：
   - `total_unarchived`：未归档的包数（列表接口默认过滤 archived）
   - `with_released_version`：**有 released 版本、客户端现在真能用**的包数（判据是 `current_version` 非空）
   - `draft_only` / `draft_only_codes`：建了但从未发布的包——直接点名，便于追进度
   - `current_version_stale_ref_gt0`：发布版引用了已更新资产的包数，即"该重新 compose 了"
   - `status_current_version_mismatch`：仅在数据异常时出现（`status` 与 `current_version` 由
     同一事务写，不一致说明库被手工改过）

   > 这里**没有** `released` 字段，也不要自己去数 `status == "released"`：
   > "released" 只是 `RolePackVersion.status` 的取值，RolePack 侧对应 `active`，
   > 那个条件恒为假。详见 `data-model.md` 第二节的告警。

2. 根据用户进一步要求**收敛到具体类型**：
   ```bash
   python -m scripts.vangogh_admin inventory list metric           # 列全部指标
   python -m scripts.vangogh_admin inventory list metric --stale   # 只看 stale_ref_count>0
   python -m scripts.vangogh_admin inventory detail metric mq_revenue   # 单个详情含反向引用
   python -m scripts.vangogh_admin inventory role-pack ops_analyst       # 角色包 + 全部 version
   python -m scripts.vangogh_admin inventory manifest ops_analyst v3     # 某 version 完整 manifest
   python -m scripts.vangogh_admin inventory system-agents               # 全局 agent，默认只列 active
   python -m scripts.vangogh_admin inventory system-agents --status all --group  # 按 name 聚合：active + drafts + archived 数
   python -m scripts.vangogh_admin inventory system-agent 17             # 单个 system-agent 含 content_md
   python -m scripts.vangogh_admin propose list --target-kind system_agent --status proposed  # 在审的全局 agent 提案
   ```

4. **业务库探查**（只读，方言随 `[business_db] engine`，不进 tables_meta）：
   ```bash
   python -m scripts.vangogh_admin inventory list-tables                        # 全库表名，受 allowed_schemas 限制
   python -m scripts.vangogh_admin inventory list-tables --schema main --names-only
   python -m scripts.vangogh_admin inventory introspect dwd_order_detail   # 单表字段
   python -m scripts.vangogh_admin inventory query --sql "SELECT count(*) FROM xx"          # 只读 ad-hoc（需 duckdb.query 权限）
   python -m scripts.vangogh_admin inventory query --sql @verify.sql --limit 50 --csv
   ```
   `inventory query` 服务端用只读账号 + 只读会话 + 每次落审计；写入 / DDL 会被拒成 `BACKEND_SQL_ERROR`。仅用于提案验证、小样探查，**不要拿它做生产取数**（生产取数仍走 `sql_template` + 客户端 gateway）。

3. 给用户的输出**永远带结构**：
   - 表格列出 `code / name / enabled / stale_ref_count`，按 `stale_ref_count` 降序
   - 列出关键发现（"以下 3 个指标被 ≥2 个角色包引用且 enabled=false，建议复活或下线相关角色包"）
   - 如果用户没明说"全部"，**默认只显示前 20 行**，告知"还有 N 条，需要全列吗？"

4. 需要**深度健康度审计**（找重复 / 找断裂引用 / 清外链 PII / 检查 table_acl 漂移）时，跳 `references/scenario-governance.md`（`inventory audit-role`）——本场景只回答"现在是什么样"，那个场景回答"哪里不健康该怎么修"。

## 易踩的坑

- `GET /metrics/{id}` 的 id 是数据库自增 id 不是 code；列表里把 id↔code 都给出来，让后续接口好用
- `GET /tables/{name}` 用 `name` 不是 id；URL 里需要 quote
- `stale_ref_count` 反映"在角色包 manifest 快照里的 content_hash 与现在不一致的引用数"。值大不代表资产坏了——只是有角色包"还没拉最新"；要不要重组由运营决定，**本 skill 不自动触发 compose**
- 角色包 `current_version` 字段为 null 时该角色包还从未发布过——做诊断时单独提醒一下

## 输出模板

```
## vangogh 现状盘点（{时间戳}）

### 资产规模
- 指标 metric: {n}（其中 disabled {x}，stale_ref>0 共 {y}）
- 方法论 method: {n}
- SQL 模板 sql_template: {n}
- 系统提示词 system_prompt: {n}
- 工作流 workflow: {n}
- 表元数据 table_doc: {n}

### 角色包
共 {total_unarchived} 个（未归档），其中 {with_released_version} 个有已发布版本；
仅草稿 {draft_only} 个（{draft_only_codes}）；发布版存在过时引用 {current_version_stale_ref_gt0} 个。

| code | name | current_version | status | 版本数 | 发布版过时引用数 | pinned token 总数 |
|---|---|---|---|---|---|---|

### 全局 agent
| name | active version | draft 版本数 | 在审提案 id |
|---|---|---|---|

### 待办
- 待审提案 proposed: {n}（最久 {created_at}）
- 待处理反馈 new: {n}（最久 {created_at}）

### 关键发现
- ...
```
