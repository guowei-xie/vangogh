# vangogh-operate

`vangogh-operate` 是 vangogh 的运营后台操作 skill。它面向管理端内容运营，不服务客户端业务分析请求。

核心职责是把后台 Admin REST API 包装成安全的对话式工作流：盘点内容资产、从外部资料萃取候选变更、消费反馈素材池生成提案、辅助审核 ChangeProposal。

## 适用场景

- 盘点指标、方法论、SQL 模板、系统提示词、工作流、表元数据和角色包现状。
- 把岗位 SOP、SQL、代码、文档或链接整理成内容资产提案。
- 扫描反馈池和素材池，生成可审核的内容优化提案。
- 检查提案 payload、revision、base_payload 和字段完整性。
- 按治理清单体检指定角色包（提示词结构、资产重复、引用健全、内容卫生），把臃肿的系统提示词拆成可复用资产。

如果用户要的是客户端侧业务分析、SQL 取数或经营诊断，应使用 vangogh 客户端技能，而不是本 skill。

## 安全原则

- 不直接写内容资产 CRUD 接口，例如 `/metrics`、`/methods`、`/sql-templates`、`/system-prompts`、`/workflows`、`/tables`。
- 所有新增和修改都必须进入 `ChangeProposal` 审核链路。
- 不自动 apply 或 reject 提案，最终签字由运营人在后台完成。
- 不调用角色包 compose 或 release，角色包重组由后台 UI 操作。
- 不在对话、日志、commit message 中暴露 admin 凭据。

## 配置

首次使用前，在 skill 根目录创建 `config.yaml`：

```yaml
admin:
  base_url: https://<网关地址>/vangogh
  # 后台个人访问令牌（PAT）：运营后台「后台用户」→ 打开你的账号 →「签发令牌」，明文仅展示一次。
  # 也可留空本项，改把令牌写到 ~/.vangogh/admin-token（脚本自动回退读取）。
  token: <粘贴后台 PAT>
defaults:
  reviewer_label: <你的用户名或工号>
```

后台已从账号密码改为**令牌鉴权**：脚本用 `Authorization: Bearer <token>` 调 admin REST，令牌的可写范围等同其所属后台账号被授予的 RBAC 权限。旧的 `admin.username/password` 已废弃。

建议权限：

```bash
chmod 600 config.yaml
```

脚本只读取 `config.yaml`，不读取 `config.yml`。如果脚本报配置缺失，先检查文件名。

## 命令入口

所有 API 调用都通过 `scripts/vangogh_admin.py`：

```bash
python3 -m scripts.vangogh_admin --help
```

常用只读命令：

```bash
python3 -m scripts.vangogh_admin inventory overview
python3 -m scripts.vangogh_admin inventory list metric
python3 -m scripts.vangogh_admin inventory detail sql_template <code>
python3 -m scripts.vangogh_admin propose list --status draft,proposed
python3 -m scripts.vangogh_admin material list --status available --limit 20
python3 -m scripts.vangogh_admin material get <material_id>
```

常用写入命令：

```bash
python3 -m scripts.vangogh_admin propose new \
  --target-kind metric \
  --kind new \
  --payload @payload.json \
  --summary "新增指标" \
  --rationale "基于资料萃取"
```

素材池消费优先使用：

```bash
python3 -m scripts.vangogh_admin material propose <material_id> \
  --target-kind sql_template \
  --target-code <code> \
  --kind new \
  --payload @payload.json \
  --rationale "基于素材池生成提案"
```

## 推荐工作流

### 1. 现状盘点

读取 `references/scenario-inventory.md`，先跑：

```bash
python3 -m scripts.vangogh_admin inventory overview
python3 -m scripts.vangogh_admin propose list --status draft,proposed
```

输出应包含读过的资产类型、关键 code/id、风险点和下一步建议。

### 2. 资料萃取

读取 `references/scenario-extraction.md`。批量创建 3 个及以上资产提案前，先列候选清单让运营确认。

写入前应检查：

- 目标 code 是否已存在。
- `kind=new` 是否和现有资产冲突。
- 是否已有同 target 的 draft/proposed 提案。
- payload 是否满足 `references/data-model.md` 的必填字段。

### 3. 素材池消费

读取 `references/scenario-feedback.md`。第一次在某个本地环境消费素材前，先跑：

```bash
python3 -m scripts.vangogh_admin material doctor
```

如果 `POST /admin/api/v1/feedback-materials/{id}/propose` 不支持，而 vangogh 源码已经存在该路由，说明当前后台进程大概率没有重启到最新代码。应重启 `vangogh-admin` 后再继续，不要用 `propose new` 替代素材消费链路。

原因是直建 proposal 会丢失：

- `source_material_id`
- `material_status=consumed`
- `consume_count`
- `last_proposal_id`

### 4. 提案审核辅助

读取提案详情：

```bash
python3 -m scripts.vangogh_admin propose get <proposal_id>
```

重点检查：

- 是否有 `agent` 或 `human` revision。
- `payload` 是否补齐必填字段。
- `base_payload` 与 revision 的差异是否符合提案摘要。
- `target_kind`、`target_code`、`kind` 是否匹配资产现状。

## 数据模型参考

核心字段见 `references/data-model.md`。

常见 payload 必填项：

| target_kind | 必填字段 |
|---|---|
| `metric` | `name`, `definition` |
| `method` | `name`, `description` |
| `sql_template` | `name`, `sql` |
| `system_prompt` | `name`, `content` |
| `workflow` | `name`, `workflow_md` |
| `table_doc` | `table_name`, `description`（`kind=new` 还需 `schema_name`，建议用 `--auto-fetch-columns` 让 CLI 自动从 `_introspect` 填充） |

JSON 字段如 `params_schema`、`drilldown_dims`、`columns_json`、`contract` 应传 list/dict，不要传字符串。

## 排障

### 配置缺失

确认文件存在且命名正确：

```bash
ls -l config.yaml
```

可从示例复制：

```bash
cp assets/config.example.yaml config.yaml
chmod 600 config.yaml
```

### 401 或 403

检查 `config.yaml` 中的 `admin.token`（或 `~/.vangogh/admin-token`）是否有效；令牌过期或被吊销时到后台「后台用户」→ 你的账号 →「签发令牌」重新签发。不要在对话中粘贴真实令牌。

### `material propose` 返回 405

先跑：

```bash
python3 -m scripts.vangogh_admin material doctor
```

如果 OpenAPI 未暴露 `POST /feedback-materials/{id}/propose`，优先处理后端进程版本问题：重启或升级 `vangogh-admin`。不要用直建 proposal 绕过素材池消费。

### `CP_PAYLOAD_MISSING_FIELD`

按错误里的 `missing` 字段补齐 payload 后重试，不要绕过校验。

### `CP_TARGET_EXISTS`

说明 `kind=new` 但目标 code 已存在。应让运营确认是改为 `update`，还是换一个新的 code。

### `CP_TARGET_NOT_FOUND`

说明 `kind=update` 但目标 code 不存在。应核对 code，或改为 `new`。

## 目录结构

```text
.
├── SKILL.md
├── README.md
├── assets/
│   └── config.example.yaml
├── references/
│   ├── api-reference.md
│   ├── data-model.md
│   ├── scenario-extraction.md
│   ├── scenario-feedback.md
│   ├── scenario-governance.md
│   ├── scenario-inventory.md
│   └── sql-normalization.md
└── scripts/
    ├── vangogh_admin.py                     # CLI 入口
    ├── audit.py                          # 只读体检（audit-role）
    ├── governance_checklist.yaml         # 治理清单：audit-role 的唯一判断依据
    ├── audit_duplicates_allowlist.yaml   # G19 重复对白名单
    ├── audit_patterns.yaml               # G21 内容卫生扫描模式
    ├── self_update.py                    # skill 自更新
    ├── allow_permissions.py              # 写入免确认权限
    └── _shared/                          # 与客户端插件共用的工具
```

## 维护建议

- 后端接口变更时，同步更新 `references/api-reference.md` 和 `scripts/vangogh_admin.py`。
- 新增场景时，优先写入 `references/scenario-*.md`，保持 `SKILL.md` 只描述路由和硬性规则。
- 涉及写动作的新增命令，应先提供只读 preflight 或 doctor 检查。
- 提案链路相关变更必须保留人工审核环节，不应新增自动 apply 能力。
