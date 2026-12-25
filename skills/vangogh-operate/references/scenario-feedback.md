# 素材池消费 / 反馈采纳 → 优化提案

## 触发情形

- "素材池有什么值得做的"
- "把已采纳的反馈整理成优化提案"
- "基于最近一周用户反馈，给指标库提优化"
- "feedback#42 我想接着推进"

## 两条主要路径

### A. 消费素材池生成提案（主路径）

`POST /feedback/{id}/accept` 由运营在后台触发，触发后反馈会沉淀为 `FeedbackMaterial`，状态为 `available`。Agent 读取素材、对照当前资产现状，生成完整 payload 后调用 `material propose`；该动作会一次性创建 `ChangeProposal` + `source=agent` revision，并把素材标记为 `consumed`。

本 skill 在这条路径的职责：

1. 拉取待消费素材：
   ```bash
   python -m scripts.vangogh_admin material list --status available --limit 20
   python -m scripts.vangogh_admin material list --status available --revised   # 只看经审批人修正 / 补充说明的
   ```
   列表每条带 `reviewer_revised_count`（审批人改过正文的候选数）与 `has_reviewer_note`（是否有审批说明）。
   **这两项非 0 / true 的素材优先处理**——审批人已经替你判断过「哪里不全、哪里不对」。
   输出里没有这两个字段，说明后台还没升级到支持审批修正的版本，按原流程处理即可。
   若第一次在某个本地环境消费素材，先检查运行中后台是否已暴露素材提案路由：
   ```bash
   python -m scripts.vangogh_admin material doctor
   ```
   如果 `POST /admin/api/v1/feedback-materials/{id}/propose` 显示不支持，而本地 `vangogh` 源码里已有
   `admin.routes.feedback_materials.propose_feedback_material`，优先判断为后台进程没有重启到最新代码。让开发/运营重启
   `vangogh-admin` 后再继续；不要直接改用 `propose new` 兜底，否则提案会丢失 `source_material_id`，素材也不会自动标记
   `consumed`。
2. 读取素材详情与相关现状：
   ```bash
   python -m scripts.vangogh_admin material get <material_id>
   python -m scripts.vangogh_admin inventory detail <target_kind> <target_code>
   python -m scripts.vangogh_admin propose list --status draft,proposed --target-kind <target_kind>
   ```

   > ⚠️ 素材里的 `role_pack_id` 是**反馈来源角色**，不是"目标角色"。素材作者通常只代表自己那个角色的视角，但 `target_code` 一旦命中共享资产（`metric / method / sql_template / table_doc / workflow`，或非 `<role_code>__system_prompt` 的 system_prompt），就要按 `scenario-extraction.md` Step 2.5 的"跨角色影响评估"流程走：先 `inventory detail` 看 references，对每个受影响 role_pack 跑一次 `inventory role-pack`，生成影响表 + 三选一决策（统一升级 / 角色私有化 / 协同提案）。提案建好后 `propose get <id>` 响应的 `affected_role_packs` 就是服务端口径的影响域，可直接抄进影响表。绑定角色运营（`whoami` 有 `bound_role_pack`）创建的跨角色 update 提案，最终 apply 会被 `403 SCOPE_DENIED` 拦——影响表里注明"需移交全量视角运营 apply"。

   "角色私有化"在素材场景里尤其常见——反馈方说"指标口径不对"往往只在他那个角色下不对；这种情况下应该是 `<role_pack_id 对应的 role_code>__system_prompt` 的 update（覆盖默认口径），而不是改全局 metric。
   读 `material get` 时**逐条**检查候选是否带审批人修正字段：

   | 字段 | 含义 |
   |---|---|
   | `reviewer_edited: true` | 审批人改过正文；`summary` / `diff_or_new` 已是修订版 |
   | `original` | 被改字段的提交人原稿（只含改过的字段） |
   | `reviewer_note` | 审批人的补充说明 / 纠错意见 |
   | `reviewed_by` | 修正人 |

3. 综合素材 candidates、现有资产和活跃提案，生成符合 `data-model.md` schema 的完整 payload。影响评估结论一并写进 `rationale`，让 reviewer 看得到决策依据。
   **审批人修正优先**（候选带 `reviewer_edited` 或 `reviewer_note` 时必须遵守）：
   - 以修订后的 `summary` / `diff_or_new` 和 `reviewer_note` 为准；`original` 只作背景，不得用原稿推翻修正；
   - `reviewer_note` 与正文冲突时以说明为准（说明是审批人最后的判断）；
   - `asset_payload` 是提交人原稿生成的、审批时不可编辑——与修正冲突时按修正内容重组 payload，不要照搬；
   - `rationale` 必须写明「依据审批人修正：<说明 / 改动摘要>」，让提案 reviewer 看得到修正链路。
4. 单条或两条素材可直接创建提案；批量 ≥ 3 条时先列候选让运营勾选：
   ```bash
   python -m scripts.vangogh_admin material propose <material_id> \
     --target-kind metric \
     --target-code mq_ecom_refund_rate \
     --kind update \
     --payload @payload.json \
     --rationale "基于素材池#12 修订复购率口径"
   ```
5. 写完后必须 `propose get <proposal_id>` 校验 revision 和必填字段，并在输出中回显 `proposal_id / revision_id / material_status / consume_count`。

### B. 主动扫反馈池 + 素材池 + 现状，提"我建议做哪些"

不是简单挨条转录，而是**从已积累的反馈和素材里发现模式**：

1. 先扫素材池，必要时再读反馈池：
   ```bash
   python -m scripts.vangogh_admin material list --limit 50
   python -m scripts.vangogh_admin material list --revised --limit 50   # 经审批人修正的素材，优先看
   python -m scripts.vangogh_admin feedback list --status accepted,new
   ```
2. 按 `target_kinds` / candidate `category` 聚类、按 `target_code` 或 `target_file` 去重，找到反复出现的诉求。
   审批人修正（`reviewer_edited` / `reviewer_note`）是**强信号**：同一诉求的权重高于未经修正的原稿；
   原稿与修订冲突时按修订聚类。
3. 对照 inventory，识别：
   - **缺**：多次提到但平台没有的资产
   - **错**：现有资产口径与素材不一致
   - **粗**：现有资产太泛、需要拆细
   - **冗**：相互重复的资产
4. **跨角色影响评估（共享资产必走）**：来自单一角色反馈的"错/粗"诉求最容易误伤其它角色——同一份指标在 ops 视角"错"，在 growth 视角可能正好是"对"。每条命中共享资产的候选都必须走 `scenario-extraction.md` Step 2.5 的影响评估流程：拉 `inventory detail` 看 references → 对每个受影响 role_pack 跑一次 `inventory role-pack` → 输出影响表 → 做三选一决策（统一升级 / 角色私有化 / 协同提案）。
   - **判断启发式**：诉求只出现在一个 role_pack 的素材里 + 共享资产被 ≥2 个角色引用 → 默认走"角色私有化"；只有当诉求在多个 role_pack 里都被反复提到、且 inventory 复核证实口径确实是错的，才走"统一升级"。
5. 把每个发现转为一个候选提案。来自素材池的候选优先走 `material propose`；没有素材来源的外部归纳才复用 `scenario-extraction.md` 的 `propose new`。"角色私有化"分支生成的提案 target 应该是 `<role_code>__system_prompt`，不是原共享资产 code。

## 输出规范

给运营的总结必须答这三个问题：

- **现状**：扫了多少素材 / 反馈、覆盖哪些角色包
- **建议**：列出 N 个提案，每个含 target_kind / 现有 vs 建议、`affected_role_packs`（受影响角色包 code）、采用了"统一升级 / 角色私有化 / 协同提案"哪种决策
- **依据**：每条建议链回到具体 material#id、feedback#id 与 candidate id，方便运营回溯；共享资产改动必须附影响表或链回 rationale

模板：
```
## 素材池优化提案（基于 {n} 条素材）

### 素材分布
- 待消费素材: 18 条（其中经审批人修正 / 补充说明 5 条）；已消费可复用素材: 6 条
- 涉及角色包: ops_analyst (12 条), growth_analyst (8 条)
- 集中诉求 top3:
  1. mq_revenue 口径需区分含税/不含税（出现 5 次）
  2. 缺少"按渠道 7 日留存"SQL 模板（出现 3 次）
  3. 现有方法论 mth_funnel 太短缺案例（出现 2 次）

### 建议提案（已落库）
| material_id | proposal_id | target | kind | affected_role_packs | 决策 | 状态 |
|---|---|---|---|---|---|---|
| 12 | 156 | system_prompt ops_analyst__system_prompt | update | ops_analyst (角色私有) | 角色私有化（共享 mq_revenue 不动） | consumed |
| 15 | 157 | sql_template sql_channel_retention_7d | new | none (新资产) | — | consumed |
| 18 | 158 | method mth_funnel | update | ops_analyst, growth_analyst | 统一升级（两角色都接受） | consumed |

### 跳过
- 已归档素材：不消费，除非运营明确 restore
- 重复 candidate：仅取最新或最完整的一条
- 因影响评估改走角色私有化：material#12 原想直接改共享 mq_revenue，因 growth_analyst 重度依赖旧口径，改在 ops_analyst__system_prompt 里覆盖
```

## 易踩的坑

- 反馈池里的 `candidates_json.category` 限定 4 类（metric / sql_template / method / table_doc）。涉及 system_prompt / workflow 的诉求要**绕走直建 proposal**。
- `target_file` 是反馈方主观给的文件名，**不要把它当 code 用**。提交前要显式核对或指定 `target_code`。
- `accept_feedback` 现在只把反馈沉淀为素材，不会自动生成 proposal。要生成提案必须走 `material propose`。
- `material propose` 返回 405 时，先跑 `material doctor` 看运行中 OpenAPI。若源码已有路由但 OpenAPI 缺失，这是服务未重启或未升级，不是 payload 问题；不要通过直建 proposal 绕过素材消费链路。
- 已消费素材仍会被默认拉取，可复用；已归档素材默认排除且不能创建提案。
- 素材候选带 `original` 时，`summary` / `diff_or_new` 已是审批人修订版——别把 `original` 当正文用，也别因为与原反馈对不上就判为脏数据。
- 素材里的 `diff_or_new` 可能是自然语言不是结构化字段。这时 payload 要由 skill 重新组织成 schema，`rationale` 里引用素材原文。
