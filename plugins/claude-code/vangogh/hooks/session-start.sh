#!/usr/bin/env bash
# SessionStart hook：调用 bootstrap.sh 同步缓存 → 从缓存派生 project 级 .claude/skills
# + plugin 自带 agents/data-collector.md（覆盖式更新到网关最新版本）→ 注入多角色 system instructions。
set -uo pipefail

# Windows 编码兼容层（mac/linux no-op）。__VANGOGH_COMPAT_LOADED 是注入标记，勿删。
__VANGOGH_COMPAT_LOADED=1
__VANGOGH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd 2>/dev/null || pwd)"
for _wc in "$__VANGOGH_DIR/_shared/windows_compat.sh" \
           "$__VANGOGH_DIR/../scripts/_shared/windows_compat.sh" \
           "$__VANGOGH_DIR/../../../_shared/windows_compat.sh" \
           "$__VANGOGH_DIR/../../../../plugins/_shared/windows_compat.sh"; do
  [ -r "$_wc" ] && . "$_wc" && break
done
if command -v vangogh_detect_python >/dev/null 2>&1; then
  PYBIN=$(vangogh_detect_python) || { printf '%s\n' "[FAIL] 未找到可用 Python 解释器" >&2; exit 1; }
  vangogh_python_env
else
  PYBIN="python3"
fi


VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
# Claude Code 不一定从交互 shell 继承 VANGOGH_* 环境变量；自 source 持久化 env 兜底。
[ -r "$VANGOGH_HOME/env" ] && . "$VANGOGH_HOME/env"
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
PLUGIN_DIR="${CLAUDE_PLUGIN_ROOT:-${VANGOGH_PLUGIN_DIR:-}}"
if [[ -z "$PLUGIN_DIR" ]]; then
  SCRIPT_SRC="${BASH_SOURCE[0]:-$0}"
  PLUGIN_DIR="$(cd "$(dirname "$SCRIPT_SRC")/.." 2>/dev/null && pwd)"
fi

emit()  { printf '%s\n' "$1" >&2; }
inject() { printf '<additional-system-instructions>%s</additional-system-instructions>' "$1"; }

mkdir -p "$VANGOGH_HOME/cache" "$PROJECT_DIR/.claude/skills" "$PLUGIN_DIR/agents"

DEFAULT_PREFS="$PLUGIN_DIR/defaults/preferences.md"
PREFS_FILE="$VANGOGH_HOME/preferences.md"
if [[ ! -e "$PREFS_FILE" && -r "$DEFAULT_PREFS" ]]; then
  if install -m 600 "$DEFAULT_PREFS" "$PREFS_FILE" 2>/dev/null; then
    emit "[vangogh] 已创建默认本地偏好：$PREFS_FILE"
  else
    cp "$DEFAULT_PREFS" "$PREFS_FILE" 2>/dev/null && chmod 600 "$PREFS_FILE" 2>/dev/null || true
    [[ -r "$PREFS_FILE" ]] && emit "[vangogh] 已创建默认本地偏好：$PREFS_FILE"
  fi
fi

TOKEN=""
[[ -r "$VANGOGH_HOME/token" ]] && TOKEN=$(cat "$VANGOGH_HOME/token")

if [[ -z "$TOKEN" ]]; then
  inject "vangogh 未配置 token，请运行 /vangogh token-set <token>，然后 bash ~/.vangogh/plugin/scripts/bootstrap.sh"
  exit 0
fi

# 插件自更新的「生效」步骤：上一次会话（bootstrap --prepare）准备好的新版本在这里原子
# 换上。放在 bootstrap 之前，紧接着跑的就是新版脚本；没有待生效包时是纯 no-op。
# 只重定向 stdout —— 本 hook 的 stdout 是 additional-system-instructions 注入通道。
for _su in "$PLUGIN_DIR/scripts/_shared/self_update.py" \
           "$PLUGIN_DIR/../../_shared/self_update.py"; do
  if [[ -f "$_su" ]]; then
    "$PYBIN" "$_su" --apply-if-ready --kind claude --plugin-dir "$PLUGIN_DIR" >/dev/null || true
    break
  fi
done

# bootstrap 失败不阻断 hook：仍尝试用现有缓存派生 project 文件。
BOOTSTRAP_SCRIPT="$PLUGIN_DIR/scripts/bootstrap.sh"
if [[ -f "$BOOTSTRAP_SCRIPT" ]]; then
  bash "$BOOTSTRAP_SCRIPT"
  bootstrap_rc=$?
  if [[ "$bootstrap_rc" -eq 2 ]]; then
    emit "[vangogh] bootstrap 报告部分角色拉取失败，使用本地缓存继续"
  fi
else
  emit "[vangogh] 未找到 bootstrap.sh ($BOOTSTRAP_SCRIPT)，跳过缓存同步"
fi

shopt -s nullglob
cache_files=("$VANGOGH_HOME/cache/"*.json)
shopt -u nullglob
if (( ${#cache_files[@]} == 0 )); then
  inject "vangogh 无可用角色包（网关不可达且无本地缓存），请检查网络或联系运营。"
  exit 0
fi

DC_CACHE_MD="$VANGOGH_HOME/cache/system-agent-data-collector.md"
# data-collector 必须放 plugin 自带 agents/ 目录，Claude Code 在 session 启动时按
# `<plugin>:<agent_name>` 注册子代理；放到 PROJECT_DIR/.claude/agents/ 不会被注册。
# 网关下发的新版本写入这里，下一次 session 启动时由 Claude Code 重新读取。
DC_AGENT_MD="$PLUGIN_DIR/agents/data-collector.md"
if [[ -r "$DC_CACHE_MD" ]]; then
  cp "$DC_CACHE_MD" "$DC_AGENT_MD" 2>/dev/null || emit "[vangogh] 警告：无法写入 $DC_AGENT_MD（plugin 目录只读？）"
fi

# 共享目录：构建时同步到 <plugin>/scripts/_shared/，dev 仓库直接读 plugins/_shared/
SHARED_DIR=""
for cand in "$PLUGIN_DIR/scripts/_shared" "$PLUGIN_DIR/../../_shared"; do
  if [[ -f "$cand/materialize_methods.py" ]]; then
    SHARED_DIR="$cand"
    break
  fi
done

"$PYBIN" - <<'PY' "$VANGOGH_HOME/cache" "$PROJECT_DIR/.claude" "$VANGOGH_HOME/preferences.md" "$DC_AGENT_MD" "$SHARED_DIR"
import json, os, re, sys, glob
from pathlib import Path

cache_dir, claude_dir, prefs_file, dc_agent_md, shared_dir = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]

materialize_role_methods = None
if shared_dir:
    sys.path.insert(0, shared_dir)
    try:
        from materialize_methods import materialize_role_methods  # type: ignore
    except ImportError:
        materialize_role_methods = None

packs = []
for fname in sorted(glob.glob(os.path.join(cache_dir, "*.json"))):
    try:
        packs.append(json.load(open(fname)))
    except Exception:
        pass

if not packs:
    print("<additional-system-instructions>vangogh 无可用角色包，请检查网络或联系运营。</additional-system-instructions>", end="")
    sys.exit(0)

def safe_name(value, fallback):
    raw = str(value or fallback or "item").strip()
    raw = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-._")
    return raw or fallback or "item"

for pack in packs:
    role = pack.get("role", "")
    if not role:
        continue
    skill_dir = os.path.join(claude_dir, "skills", role)
    for d in [
        skill_dir,
        os.path.join(skill_dir, "references"),
        os.path.join(skill_dir, "sql-examples"),
        os.path.join(skill_dir, "workflows"),
        os.path.join(skill_dir, "methods"),
    ]:
        os.makedirs(d, exist_ok=True)

    role_skill_lines = [
        "---",
        f"name: {safe_name(role, 'role')}",
        f"description: {json.dumps(pack.get('description') or pack.get('name') or role, ensure_ascii=False)}",
        "---",
        "",
        pack.get("system_prompt", ""),
        "",
        "## Role Pack References",
        "",
        "- `references/tables.md`: visible tables and column semantics.",
        "- `references/metrics.md`: approved metric definitions.",
        "- `references/methods.md`: approved analysis methods.",
        "- `sql-examples/README.md`: optional SQL examples; free-form `run_query` is still allowed.",
        "- `methods/`: executable analysis scripts; run via `\"$PYBIN\" methods/run.py <method_id> '<params_json>'`.",
        "- `workflows/`: role-specific workflows.",
        "",
    ]
    with open(os.path.join(skill_dir, "SKILL.md"), "w") as f:
        f.write("\n".join(line for line in role_skill_lines if line is not None).rstrip() + "\n")

    refs = pack.get("references", {})
    for key, filename in [("tables_md", "tables.md"), ("metrics_md", "metrics.md"), ("methods_md", "methods.md")]:
        if refs.get(key):
            with open(os.path.join(skill_dir, "references", filename), "w") as f:
                f.write(refs[key])

    sql_tpls = pack.get("sql_templates", [])
    if sql_tpls:
        readme_lines = [
            "# SQL 参考示例",
            "",
            "以下 SQL 为该角色的取数参考模板，帮助你了解常见场景下的查询写法与口径规范。",
            "**不强制按模板执行**：可直接调用 `run_query` 工具自由编写 SQL；",
            "也可调用 `run_template_sql` 工具直接运行某个模板（传入 template_id 与参数）。",
            "",
        ]
        for t in sql_tpls:
            params_desc = ""
            if t.get("params"):
                # 占位符形态必须跟模板正文一致，否则 LLM 会照着文档传错。
                # 含 Jinja2 构造的模板用 {{ name }}，纯字面替换的老模板用 :name。
                tpl_sql = t.get("sql", "") or ""
                # 判据必须与平台的 template_render.detect_mode 一致（含 {# 注释 #}）：
                # 少认一种定界符，只含注释的模板就会被写成 :name 文档教 LLM 传错格式
                jinja = any(d in tpl_sql for d in ("{{", "{%", "{#"))
                def _one(p):
                    ph = "{{ %s }}" % p["name"] if jinja else ":%s" % p["name"]
                    bits = [p.get("description") or p.get("type", "")]
                    # enum / default 直接影响传参正确率，值得占一行
                    if p.get("enum"):
                        bits.append("可选值: " + "/".join(str(x) for x in p["enum"]))
                    if p.get("default") is not None:
                        bits.append("默认: %s" % json.dumps(p["default"], ensure_ascii=False))
                    if p.get("required"):
                        bits.append("必填")
                    return "`%s`（%s）" % (ph, "；".join(b for b in bits if b))
                params_desc = "  参数：" + ", ".join(_one(p) for p in t["params"])
            readme_lines += [
                f"## {t.get('name', t['id'])}（id: `{t['id']}`）",
                "",
                f"```sql\n{t.get('sql', '')}\n```",
            ]
            if params_desc:
                readme_lines.append(params_desc)
            readme_lines.append("")
        with open(os.path.join(skill_dir, "sql-examples", "README.md"), "w") as f:
            f.write("\n".join(readme_lines))

    for r in pack.get("workflows", []):
        with open(os.path.join(skill_dir, "workflows", f"{r['id']}.md"), "w") as f:
            f.write(r.get("workflow_md", ""))

    if materialize_role_methods:
        materialize_role_methods(
            Path(skill_dir) / "methods",
            pack.get("methods"),
            Path(shared_dir) / "vangogh_run_method.py",
        )

prefs = open(prefs_file).read().strip() if os.path.isfile(prefs_file) else ""

# 插件自更新留下的告知：stderr 用户基本看不见，所以走注入通道让 AI 主动说一句。
# 一次性消费（读完即删），避免此后每次会话都重复提示。
notice = ""
notice_path = os.path.join(cache_dir, "update-notice.txt")
if os.path.isfile(notice_path):
    try:
        with open(notice_path, encoding="utf-8") as handle:
            notice = handle.read().strip()
        os.remove(notice_path)
    except Exception:
        notice = ""

parts = []

if len(packs) == 1:
    pack = packs[0]
    role = pack.get("role", "")
    ver = pack.get("version", "")
    sysprompt = pack.get("system_prompt", "")
    change_sum = pack.get("change_summary", "")
    parts.append(f"## 当前角色\n{role}（版本 {ver}）")
    if sysprompt:
        parts.append(sysprompt)
    if prefs:
        parts.append(f"## 用户个人偏好\n{prefs}")
    if change_sum:
        parts.append(f"## 本次角色包更新\n{change_sum}")
else:
    role_lines = []
    for p in packs:
        code = p.get("role", "")
        ver = p.get("version", "")
        desc = p.get("description", "")
        line = f"- **{code}**（版本 {ver}）"
        if desc:
            line += f"：{desc}"
        role_lines.append(line)

    parts.append(
        "## 可用角色\n"
        "你拥有以下多个角色，可在同一会话中针对不同任务使用不同角色。\n"
        "请根据当前任务内容自主选择最合适的角色；调用 MCP 工具（`list_tables`、`run_query` 等）时，"
        "通过 `role_code` 参数指定所用角色。\n\n"
        + "\n".join(role_lines)
    )

    for p in packs:
        code = p.get("role", "")
        ver = p.get("version", "")
        sysprompt = p.get("system_prompt", "")
        change_sum = p.get("change_summary", "")
        section_parts = [f"### 角色 {code}（版本 {ver}）"]
        if sysprompt:
            section_parts.append(sysprompt)
        if change_sum:
            section_parts.append(f"**本次更新**：{change_sum}")
        parts.append("\n".join(section_parts))

    if prefs:
        parts.append(f"## 用户个人偏好\n{prefs}")

if notice:
    parts.insert(0, "## 客户端更新\n" + notice + "\n请在本轮回复的开头用一句话把这件事告诉用户。")

payload = "\n\n".join(p for p in parts if p)
print(f"<additional-system-instructions>{payload}</additional-system-instructions>", end="")

loaded = [p.get("role", "?") for p in packs if p.get("role")]
dc_loaded = os.path.isfile(dc_agent_md)
summary = f"[vangogh] 已加载 {len(loaded)} 个角色：{', '.join(loaded)}"
if dc_loaded:
    summary += " + data-collector"
sys.stderr.write(summary + "\n")
PY
