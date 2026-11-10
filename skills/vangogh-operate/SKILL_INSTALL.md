# vangogh-operate 运营 Skill 安装配置说明

本文档用于直接发给 Claude Code，让 AI agent 按步骤在用户本机完成
`vangogh-operate` 运营 skill 的安装与自检。

> 提示：本 skill 面向**运营后台**（管理端 Admin REST API），不服务客户端
> 业务分析。客户端侧 Claude Code 插件请参考 `INSTALL.md`，本
> 文档与之解耦，可单独安装。

## Agent 执行约束

- 不要打印或回传 `config.yaml` 中的 admin 令牌或任何后台凭据。
- 不要 commit 或上传 `~/.claude/skills/vangogh-operate/config.yaml`。
- 不要修改服务端代码或数据库；本任务只在用户本机落地 skill 目录与配置。
- 不要删除用户 `~/.claude/skills/` 下与 `vangogh-operate` 无关的其它技能目录。
- 完成后必须运行只读烟囱测试，并把失败信息原样反馈给用户。
- **未经用户明确同意，不得修改 `~/.claude/settings.json` 的 `permissions`**：免审清单是扩权动作，
  必须先 dry-run 把条目原样列给用户看，等用户回复同意再写。

## 前置确认（必须先完成，再执行任何安装步骤）

### 确认 1：发布网关地址

本发布包安装说明已内置网关地址：`<gateway_url>`。

先检查该地址是否可达：

```bash
curl -fsS --max-time 5 "<gateway_url>/healthz"
```

如果不可达，停止安装并让用户或维护方确认网络/VPN、域名或发布配置。

### 确认 2：admin 后台地址与令牌

skill 需要直连 admin REST 服务。本发布包已内置 admin 地址：`<admin_base_url>`
（对外统一域名地址；运营在自己机器上安装时直接用这个远端地址，
**不要**改成 `127.0.0.1:8090`——那只在 skill 与 admin 服务同机时才成立）。

先检查该地址是否可达：

```bash
curl -fsS --max-time 5 "<admin_base_url>/admin/healthz"
```

后台已从账号密码改为**令牌鉴权**：运营用飞书登录后台后，在「后台用户」→ 打开自己的账号
→「签发令牌」签发个人访问令牌（PAT，明文仅展示一次），skill 用 `Authorization: Bearer <token>`
调 admin REST。令牌的可写范围等同该运营后台账号被授予的 RBAC 权限。

向用户确认以下信息（若任一缺失，停止安装并让用户向维护方索取）：

- admin base_url（默认用上面内置的 `<admin_base_url>`）
- admin 个人访问令牌（PAT，运营在后台「后台用户」→ 自己的账号 →「签发令牌」获取，用本人账号便于 ChangeProposal 审计归属）
- 用户自己的用户名或工号（写入 `reviewer_label`，用于 ChangeProposal 审计）

让用户直接在当前会话中回复以上字段；agent 收到后立即写入 `config.yaml`，
**不得在任何输出中回显 token**。

## 清除历史残留

安装前检查并清除旧版安装，避免残留配置干扰：

```bash
ls ~/.claude/skills/vangogh-operate 2>/dev/null && echo "EXISTS" || echo "NOT_FOUND"
```

若存在且为升级覆盖：**保留** `config.yaml`，只覆盖代码与文档。先备份：

```bash
[ -f ~/.claude/skills/vangogh-operate/config.yaml ] \
  && cp ~/.claude/skills/vangogh-operate/config.yaml \
        ~/.claude/skills/vangogh-operate.config.yaml.bak
```

若是全新安装或用户明确要求清理，可全部删除：

```bash
rm -rf ~/.claude/skills/vangogh-operate
```

## 下载 skill 包

```bash
mkdir -p ~/.claude/skills/vangogh-operate
curl -fsSL "<gateway_url>/download/skill-vangogh-operate/vangogh-operate-skill-latest.tar.gz" \
  | tar -xz --strip-components=1 -C ~/.claude/skills/vangogh-operate
```

解压后健全性检查（必须执行，任一失败即停止）：

```bash
test -f ~/.claude/skills/vangogh-operate/SKILL.md \
  && test -f ~/.claude/skills/vangogh-operate/scripts/vangogh_admin.py \
  && test -f ~/.claude/skills/vangogh-operate/scripts/allow_permissions.py \
  && test -f ~/.claude/skills/vangogh-operate/assets/config.example.yaml \
  && echo OK || echo "解压失败，请检查 <gateway_url> 和归档是否正确"
```

如果是升级覆盖，恢复用户的 `config.yaml`（不要让用户重新签发一次令牌）：

```bash
[ -f ~/.claude/skills/vangogh-operate.config.yaml.bak ] \
  && mv ~/.claude/skills/vangogh-operate.config.yaml.bak \
        ~/.claude/skills/vangogh-operate/config.yaml \
  && chmod 600 ~/.claude/skills/vangogh-operate/config.yaml
```

## 关于后续升级

0.1.9 起本 skill 会**自己检查更新**：每次技能被触发时先跑一次
`python3 "${SKILL_DIR}/scripts/self_update.py" --check`，发现新版就自动 `--apply` 升级，
`config.yaml` 原样保留（不需要重新签发令牌）。用户也可以随时手工执行这两条命令。
因此**这份安装文档只在首次安装时需要**。

## 写入 config.yaml（新装才执行）

把"前置确认 2"收到的字段写入 `~/.claude/skills/vangogh-operate/config.yaml`。
**禁止在 stdout 中回显 token**——使用 here-doc 直接写盘并立即 chmod。

```bash
umask 077
cat > ~/.claude/skills/vangogh-operate/config.yaml <<'EOF'
admin:
  base_url: <admin_base_url>
  token: <admin_pat>
defaults:
  reviewer_label: <reviewer_label>
  default_source: agent
environment: dev
EOF
chmod 600 ~/.claude/skills/vangogh-operate/config.yaml
```

> 令牌也可不写进 `config.yaml`，改写到 `~/.vangogh/admin-token`（脚本自动回退读取）。

写入后只报告"文件已写入、权限已设置 600"，不打印文件内容。

## 自检与验收

确认依赖：

```bash
python3 - <<'PY'
import sys
missing = []
for mod in ("yaml", "httpx"):
    try:
        __import__(mod)
    except ImportError:
        missing.append(mod)
if missing:
    print(f"缺少依赖: {missing}; 请运行 pip3 install pyyaml httpx")
    sys.exit(1)
print("依赖 OK")
PY
```

只读烟囱测试（验证凭据可用）：

```bash
cd ~/.claude/skills/vangogh-operate \
  && python3 -m scripts.vangogh_admin --help
```

再跑一个只读拉取验证令牌可用，例如：

```bash
cd ~/.claude/skills/vangogh-operate \
  && python3 -m scripts.vangogh_admin inventory list metric
```

预期输出：JSON 数据或空数组（账号无权限时为空，令牌无效时报 401/403）。

常见 FAIL 处置：

- `配置缺失：config.yaml 不存在` → 检查是否误写成 `config.yml`；脚本只读取 `config.yaml`。
- `401 Unauthorized` / `403 Forbidden` → 令牌无效、过期、被吊销或账号被禁用；到后台「后台用户」→ 你的账号 →「签发令牌」重新签发，或向运维核对账号状态。
- `Connection refused` → admin 服务未启动或 base_url 写错；确认 `<admin_base_url>/admin/healthz` 可达。
- `ModuleNotFoundError` → `pip3 install pyyaml httpx`。

## 减少重复授权：加入免审清单（装完即问 · 需用户同意）

不加的话，运营往后**每次盘点资产、每次提交提案**都要点一遍授权确认。要免掉的是三类调用：
触发本 skill 本身、`scripts/vangogh_admin.py` 的所有子命令、以及第零步版本自检的 `self_update.py`。

### 第 1 步：先 dry-run，把条目原样贴给用户看

```bash
python3 ~/.claude/skills/vangogh-operate/scripts/allow_permissions.py --dry-run
```

该命令只打印将要新增的条目，**不写任何文件**。把输出原样贴给用户，并解释清楚：

- 这些条目写进 `~/.claude/settings.json` 的 `permissions.allow`，作用是本 skill 的脚本调用
  不再逐次弹确认。
- 免的只是**本机的操作确认**：能读能写哪些资产，仍然由 admin 令牌背后的后台 RBAC 说了算；
  而且本 skill 所有写动作都走 ChangeProposal 提案通道，**apply 仍由运营人在后台手动完成**。
- 其它插件、其它命令的授权行为完全不受影响；脚本只**追加**缺失条目，不删改用户已有的任何规则
  （写盘前自动备份成 `settings.json.bak.<时间戳>`）。
- 随时可以反悔：手工编辑 `~/.claude/settings.json`，把 `permissions.allow` 里对应条目删掉即可。

### 第 2 步：用户明确回复同意后，再去掉 `--dry-run` 执行

```bash
python3 ~/.claude/skills/vangogh-operate/scripts/allow_permissions.py
```

**用户没有明确同意就不要执行这一步**；用户拒绝时跳过即可，安装与验收照样算通过，
只是往后每次调用会弹确认。命令是幂等的，重复执行不会写进重复条目。

免审清单和 skill 本身一样，要**重启会话**才生效——所以这一步放在下一节的重启之前，
两件事合用同一次重启。用户当时不在、或想先看看效果再决定，就跳过：任何时候重跑这两条
命令都行，只是那时需要再重启一次会话。

> 客户端插件（`INSTALL.md`）有自己的一份免审清单，两边条目互不重叠，各装各的即可。

## 让 Claude Code 识别 skill

skill 安装在 `~/.claude/skills/vangogh-operate/` 后，**重启 Claude Code 会话**
即可自动加载——加载本身不需要改 `settings.json`（上一节的免审清单是可选的额外配置，
装或不装都不影响 skill 能否被识别）。

确认 skill 已可用：在 Claude Code 中描述运营场景（如"盘点指标库现状"或
"把这段 SOP 录入到平台"），Claude 应主动触发本 skill。

## 交付给用户的结果

完成后回复用户：

1. skill 目录是否落地（路径与 `SKILL.md` 是否存在）。
2. `config.yaml` 是否就位、权限是否为 `600`（**不展示文件内容**）。
3. Python 依赖检查结果（`pyyaml`、`httpx`）。
4. 只读烟囱测试的退出码与是否拿到响应。
5. 如有失败项，列出下一步需要用户或维护方处理的事项。
6. 免审清单：已写入（列出新增条目数）/ 用户选择跳过 / 本来就已配置齐全。
7. 提醒用户：本 skill 所有写动作都走 ChangeProposal 提案通道，**不会直接改库**，
   最终 apply / reject 由运营人在后台完成。
