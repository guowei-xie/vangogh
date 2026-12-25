# 角色治理

把一个角色包从「什么都塞在系统提示词里」收敛成「瘦提示词 + 可复用资产」，并保证它用到的资产不重复、引用健全、
内容干净。治理的判断标准**只有一份**：
`scripts/governance_checklist.yaml`。本文讲怎么用这份清单，不重复罗列条目——查标准、增删标准都去那份文件。

**核心约束**：`audit-role` 只读，不起提案。拆分候选必须列给用户勾选后，才逐条走 `propose`；apply / compose / release
仍由运营在后台手工执行（见 `SKILL.md` 红线）。

## 什么时候该治理

先跑横向表，按 error → warn → 提示词体量排序，排在前面的优先：

```bash
python3 -m scripts.vangogh_admin inventory audit-role --all
```

| 列 | 含义 |
|---|---|
| `prompt` | 角色私有提示词字符数（后台现值，不含 compose 期注入的平台全局前缀） |
| `refs` | 提示词里引用到的资产 code 数（`[[code]]` + 约定前缀 code） |
| `metric/method/sql/wf` | 当前版本绑定的资产数 |
| `tables` | 当前版本授权的表数（`table_acl` 条数） |
| `E/W/I` | 清单 auto 条目命中的 error / warn / info 数 |

表格之后是**平台级**一节：资产健康条目（G19~G21）里不归属任何角色的发现——孤儿资产、未绑定资产之间的重复等。
它们没有角色可挂，只在 `--all` 里出现。绑定角色运营（`whoami` 有 `bound_role_pack`）只看得到本角色包，`--all` 会跳过平台级这一段并说明原因——孤儿判定需要全量视角，不要据此告诉用户「平台没有孤儿」。

典型信号：体量大且 `refs=0`（资产绑定了但提示词不路由）、表数多且命中「表名作标题」（提示词在抄表字典）、
上游一变就要整篇重写提示词。

## 治理流程

### 1. 体检

```bash
python3 -m scripts.vangogh_admin inventory audit-role <role_code>          # 人类可读
python3 -m scripts.vangogh_admin inventory audit-role <role_code> --json   # 喂给后续步骤
```

输出三部分：
- `metrics`：体量指标
- `findings`：auto 条目的命中（`category = <条目id>_<detector>`），`suggestion` 带该条的 `why` / `remedy` / `exemptions`。
  角色级发现的处置看 `remedy`；资产健康条目（G19~G21）的发现另带原审计的 `next_command`（可直接执行的下一步命令）。
  人类可读输出里同一条目的 why / remedy 只在首条打印，其余标「同 <条目> 首条」
- `manual_checklist`：manual 条目的核对要点——脚本判不了的，由你通读提示词与绑定资产后逐条给结论（通过 / 不通过 + 依据 / 豁免 + 理由）

先看每条的 `exemptions`。豁免按特征判断，不按角色名：不预设方法论的自由探索型角色可以不拆资产；
行为协议类段落（数据来源协议、沉淀边界、不可破坏的护栏）属于提示词本职，保留不拆。

### 2. 给提示词逐段贴标签

拉提示词全文（`inventory detail system_prompt <role_code>__system_prompt`），每段标一个去向：

| 段落内容 | 去向 |
|---|---|
| 定位 / 边界 / 每轮必做 / 输出规范 / 行为协议 | 留在提示词骨架 |
| 指标公式、恒等式、可下钻维度 | metric |
| 跨列规则、口径陷阱、「别记住 → 现场怎么拿」 | method |
| 示例 SQL、发现式查询 | sql_template（Jinja 参数化） |
| 表 / 列的含义 | table_doc → `references/tables.md`；提示词只留一句用途 |
| 当期观测（行数、金额、边界月、类别个数） | 删掉，改由 sql_template 现场取 |
| 已过时 / 自相矛盾 | 确认作废，写明理由 |

这张去向表就是后面瘦身 revision 的 rationale 附表（清单「只搬迁不删口径」条目要求每段都有去向）。

### 3. 列拆分候选，让用户勾选

候选清单每行：拟建 code + kind + 名称 + 来源段落 + 是否与既有资产重复。
新建前先看体检里 G19 报出的重复副本，并用 `inventory list <kind> --search` 查同口径资产，有同口径资产就改为引用、不新建；
复用既有共享资产时按 `SKILL.md` 红线产出影响表。

### 4. 起提案（用户勾选后）

1. 每个新资产一条 `propose new --target-kind <kind> --kind new --payload @<file>.json --rationale @./<file>.txt`。
   含 SQL 的先按 `references/sql-normalization.md` 规范化，所有参数组合过 sql_guard 并实跑。
2. 提示词：`<role_code>__system_prompt` 的 update 提案，新增一个瘦身 revision，内容按骨架重写：

   ```markdown
   # <角色名>（<role_code>）
   <一段定位>
   边界：<不适用的问题> → 引导使用 <其他角色>

   ## 数据资产
   - <表中文名>（<table>）：<一句用途>
   - 列级口径以 `references/tables.md` 为准

   ## 口径红线（违反即结论错误）
   1. <一句话>（[[mth_<x>]]）
   ...

   ## 资产路由
   | 用户在问 | 指标 | 方法 | SQL 模板 |
   |---|---|---|---|
   | <问题类型> | [[mq_<x>]] | [[mth_<x>]] | [[sql_<x>]] |

   模板覆盖不到时自写 SQL，仍须遵守上面的红线与对应方法卡。

   ## 每轮必做
   ## 输出规范
   ```

   rationale 写明：原 → 新字符数、「较原版无口径删减，仅搬迁」、去向附表、「须与 #… 同批 apply」。
3. `role_pack_version` 提案：绑定新资产，`--change-summary @./<file>.txt` 写明依赖的提案号与上线顺序。

### 5. 告诉运营上线顺序

资产提案与提示词提案**同批 apply** → （涉及表元数据变化时）sync-tables → compose / apply 版本提案 → release。
顺序反了的后果写在清单「流程纪律」组各条的 `why` 里，输出时原样转述给运营。

### 6. 验收

新版本 release 后重跑 `audit-role <role_code>`：error 归零；warn 每条要么修掉、要么有写明的豁免理由。

## 资产健康条目（G19~G21）怎么处置

三条都是全平台扫描后按角色切片：本角色绑定的资产、授权表、本角色提示词上的发现进本角色体检；category 形如
`G19_duplicate`、`G20_broken_ref`、`G21_external_link`（条目 id + 原审计类别），`suggestion` 保留原审计的
`next_command` / `sanitized_payload` 等处置材料，另附清单的 `why` / `remedy`。severity 沿用原审计给每条发现的级别。

**转成提案的纪律**：先列清单（id + kind + code + category + severity + affected_role_packs）让用户勾选，**不要**默认起归档 / 清理提案。
写既有共享资产时照 `SKILL.md` 红线出影响表；绑定角色运营起的跨角色提案，apply 要移交全量视角运营。

### G19 重复资产（`asset_duplicates`）

| 层 | 含义 | severity | 下一步 |
|---|---|---|---|
| L1 name/code 别名 | 同 kind 内 name/code 归一化后相同 | error | 唯一可直接照搬的一层：出「主备方案 + 受影响角色包」，确认后保留方 `kind=update`、副本归档 |
| L2 字段语义相似 | 文本字段 token shingle jaccard ≥ `params.similarity` | warn | **候选**：通读双方完整 payload 判同义还是同名不同义，判定重复才合并 |
| L3 manifest 共现 | L2 候选对同在某角色包 | error | L2 候选对同时出现在某角色包里，所以提为 error，**仍是候选**：先通读双方完整 payload 确认重复，再合并并用 `role_pack_version` 提案推一版去掉副本 |
| L4 跨 kind 错位 | method / workflow 内嵌 SQL 与某 sql_template 高度重合 | warn | method / workflow 改为引用该模板、删内嵌 SQL，走 `kind=update` |

**只有 L1 可以直接照搬处置；L2 / L3 / L4 都是候选，必须通读双方 payload 二次确认后才起合并 / 归档提案。**

**重复对白名单**（`scripts/audit_duplicates_allowlist.yaml`，由 G19 的 `params.allowlist` 指定）：登记「人工通读后判定刻意共存」的资产对，
命中**降级为 info / `duplicate_allowlisted`** 而不是消失，`reason` / `reviewed_by` / `reviewed_at` 进 suggestion。匹配键是
`(kind, category, layer?, sorted(members))`，不是 `finding_id`（后者含相似度分数，阈值一调就漂）。新增门槛：通读双方完整 payload；
`reason` 写具体差异点；写复核人与日期，可选 `expires_at`。L1 不进白名单——真同名同 code 就该合并。

### G20 引用健全（`reference_health`）

| category | 触发条件 | 处置 |
|---|---|---|
| `orphan`（平台级） | 既不在任何 manifest 也不在任何资产文本里 | 已停用但短期保留的也会出现；与运营确认后再起 `enabled=false` 归档提案 |
| `broken_ref` | 文本提到 `mq_/mth_/sql_/sp_/wf_` 形态但不存在的 code；或工作流 `contract.depends_on_*` 的 code 不存在 / 已停用 | 改 `evidence.field` 里的死引用，走 `kind=update` |
| `contract_ref_not_in_pack` | 当前版本里工作流 contract 声明的依赖没一起编进包 | 下次 `role_pack_version` 补进 `method_codes / metric_codes`，或改正依赖声明 |
| `table_acl_stale_deny` | `!列名` 禁掉的列在真实表里已不存在——**这道保护当前失效** | 先分清改名还是下线：改名必须把新列名补进 `denied_columns`；下次 compose 时改，不改 manifest 快照 |
| `table_acl_legacy_allowlist` | `allowed_columns` 里残留正向列名（黑名单语义下不生效） | 下次 compose 改用 `denied_columns` |
| `param_unbound` | `params_schema` 与正文参数用法不一致。`sql_template.sql` 与平台同判据：含 Jinja 定界符只认 Jinja2 变量，否则只认 `:name`（SQL 注释里的不算）；`method.script_example` 只认 `params["x"]` / `params.get("x")` | 补齐或删冗余后 `kind=update`；method 这侧是真缺陷（调用方传不进参数，脚本必 KeyError） |
| `placeholder_unsupported` | legacy 模板（无 Jinja 定界符）里出现 `{name}` / `%(name)s`——平台只替换 `:name`，它们原样残留进 SQL，取数**静默为 0 行** | error；改成 `:name` 或 Jinja2 `'{{ name }}'` 后 `kind=update`，起提案前用 `run_template_sql` 与手填参数直查对比行数 |
| `template_unrenderable` | 模板含 Jinja2 但 `SUPPORTED_TEMPLATE_ENGINES` 不支持 | 随平台能力启停，当前默认不报 |
| `template_identifier_param_unsafe` | 参数落在 SQL 标识符位置且未声明 `enum`（integer/number 类型的裸参数平台按数值输出，不算标识符） | info：平台有列白名单兜底，要收窄再补 `enum` |
| `template_param_unrenderable` | 无引号位置的参数渲染必被拒：同一数值参数一处加引号一处不加（入库即拒，R9），或 bool / object / 数组直接 `{{ }}` 输出（只要传值就报错） | error；数值参数统一不加引号（平台按数值输出并自带分隔），bool 只放 `{% if %}`，数组只做 `{% for %}` 源；改完用 `run_template_sql` 实跑 |
| `template_syntax_error` | Jinja2 语法错 | error；本机装了 `jinja2` 才会跑 |

`stale_ref` 不在 G20 里扫，当前版本的过期引用由 G17 判。

### G21 内容卫生（`content_hygiene`）

扫描模式在 `scripts/audit_patterns.yaml`（由 G21 的 `params.patterns` 指定）。每条发现带：
- `evidence`：命中字段、pattern、原文 snippet
- `suggestion.sanitized_payload`：机械替换后的字段值，可存成 JSON 喂 `propose new --payload @file`
- `suggestion.sanitized_payload_diff`：供人眼通读的 diff
- `suggestion.cleanup_breaks_asset`：false 直接按 `next_command` 起 `kind=update`；true 表示清洗后必填字段失效，优先参数化改造，改不成再归档

替换只是提示，不是定论：业务允许保留的外部参考文献会被误报；`.test` 这类库名后缀可能误命中 `local_tld`，看 snippet 上下文判断。

## 维护治理清单

- **加一条标准**：在 `governance_checklist.yaml` 追加条目。`why` 必须来自一次真实治理里踩过的坑，写不出 `why` 不加。
  - 判断能机械化 → `check: {auto: <detector>}`，同时在 `scripts/audit.py` 注册同名函数：角色级判定注册进 `GOVERNANCE_DETECTORS`，
    全平台扫描后按角色切片的（如 G19~G21）注册进 `PLATFORM_AUDITS`；
    并在 `tests/unit/test_role_governance_audit.py` 补用例（未注册的 detector 会让清单加载直接报错）
  - 判断需要读懂语义 → `check: {manual: <核对要点>}`，只改 yaml
- **调阈值**：改条目的 `params`，不改代码（G19 的相似度阈值与白名单、G21 的模式表也都在 `params` 里）。
- **停用**：`enabled: false`，并在 `why` 末尾注明停用原因与日期；比直接删除更可追溯。
- **临时试验**：`audit-role --checklist @/path/to/my_checklist.yaml` 用另一份清单跑，不影响团队共享的那份。
- 清单与本文都是通用的：不写具体角色名、资产 code、提案号，示例一律用占位符。

## 易踩的坑

- 资产健康三项是**全平台扫描**（要拉全部资产详情与所有角色包 manifest），单角色体检也会跑一遍，比只看提示词慢；`--all` 下只跑一次。
  扫描失败（缺权限 / 某个角色包取不到）时整项报 warn「无法核实」，不等于通过。
- `param_unbound` 对 method 用 `locals().update(params)` 之类间接读法的脚本会整体跳过（已知盲区）；`m.params["_D"]` 这类属性访问不算入参。
  `method.script_example` 里的 `{name}` 是 f-string 插值，`params_schema: []` 是正确状态，别因此起提案。
- `template_syntax_error` 要本机装了 `jinja2` 才跑，没装就静默跳过。`SUPPORTED_TEMPLATE_ENGINES`（`scripts/audit.py`）须与平台渲染能力同步。

- `prompt_source=manifest_snapshot` 表示后台找不到该提示词资产、退回了版本快照；快照含平台全局前缀，体量会偏大约 1.5k，判断阈值时扣掉。
- 体检的是**当前版本**的绑定关系与**后台现值**的提示词；提示词已 apply 但还没 compose，会出现「提示词引用的资产未绑定」——这正是要提醒的，不是误报。
- 「当期观测」只报正文和围栏代码块里的字面量，行内代码（`` `WHERE dt = '...'` `` 这类语法示例）不报；报出的也要区分口径与观测——固定口径（如某个确定的漂移窗口）应保留。
- 「已绑定未路由」只认提示词与 method / sql_template / workflow 全文里的引用；metric 只被渲染进 `metrics.md` 不算被路由。
- 「引用的资产与数据源必须真实存在」会额外只读探查：资产列表（含已停用，`?archived=true`）、表元数据、业务库表清单（`/_introspect/duckdb/tables`，只含普通表；不在清单里的再单表探查一次，视图由此认出）、远程数据源列表与远端健康检查（`/_introspect/sources/<code>/health`，一次调用带回可查表；远端不给表清单时才退回逐表结构对比）。后两者会触达远端并记审计日志。令牌缺 `data_sources.read` 等权限、远端不可达、或业务库清单为空（`[business_mysql]` 未配置）时，结果是 warn 级的「无法核实」——**不等于通过**，补权限或等远端恢复后重跑。`--all` 下同一份探查只拉一次；某个角色取数失败（404/403）只会进「跳过」行，不中断整批。
- 提到系统提示词（`sp_*`、`<role>__system_prompt`）不算资产引用，不参与「引用必须已绑定 / 必须存在」。
- 长文本参数只有 `@/`、`@~`、`@./`、`@../` 或 Windows 盘符（如 `@C:\`）开头才按文件读；`@张三 请审核` 这类提及照常当正文。
- 长文本 rationale / change_summary 用 `@path` 传，避免长文本在命令行转义中被破坏。
