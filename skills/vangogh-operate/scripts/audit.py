"""角色治理体检模块（``vangogh_admin.py inventory audit-role``）。

按 ``governance_checklist.yaml`` 逐条体检角色包：auto 条目出 finding，manual 条目出核对清单。
其中「资产健康」组复用三项全平台审计，按角色归属切片：

- ``audit_duplicates``：name/code 别名、字段语义相似（token shingle jaccard）、manifest 共现、跨 kind 错位
- ``audit_references``：孤儿资产、文本反向引用断裂、table_acl 列漂移、params_schema 自洽
- ``audit_content``：外链 / 本地路径 / PII / 环境硬编码 / 主语污染，附 sanitized payload diff 与 ``cleanup_breaks_asset`` 判定

设计原则：脚本只产候选 finding，**不下语义合并/清理结论**——最终判断与提案撰写交给上层 LLM
工作流（见 ``references/scenario-governance.md``）。所有动作均为只读，不写后台。
"""
from __future__ import annotations

import datetime as _dt
import difflib
import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import yaml

# 与 data-model.md 同步：每类资产必填字段（kind=new 视角；audit 把这里也用于判断 cleanup 后是否变废）。
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "metric": ("name", "definition"),
    "method": ("name", "description"),
    "sql_template": ("name", "sql"),
    "system_prompt": ("name", "content"),
    "workflow": ("name", "workflow_md"),
    "table_doc": ("table_name", "description"),
}

# 每类资产的"主文本字段"：duplicate L2、content 扫描默认扫这些。
TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    "metric": ("definition", "name"),
    "method": ("description", "script_example"),
    "sql_template": ("sql", "name"),
    "system_prompt": ("content",),
    "workflow": ("workflow_md", "name"),
    "table_doc": ("description",),
}

# 与 scenario-extraction.md 现实命名族对齐：mq_ / mth_ / sql_ / sp_ / wf_ 是约定前缀。
ASSET_CODE_PREFIX: dict[str, tuple[str, ...]] = {
    "metric": ("mq_",),
    "method": ("mth_",),
    "sql_template": ("sql_",),
    "system_prompt": ("sp_",),
    "workflow": ("wf_",),
}
# 角色私有提示词的 code 形如 <role_code>__system_prompt
SYSTEM_PROMPT_SUFFIX = "__system_prompt"


def is_system_prompt_code(code: str) -> bool:
    return code.startswith(ASSET_CODE_PREFIX["system_prompt"]) or code.endswith(SYSTEM_PROMPT_SUFFIX)


class RequestFailedError(Exception):
    """后台 HTTP 失败（带 status_code）。CLI 入口未接住时转成退出码 1；只读体检按状态码降级。"""

    def __init__(self, status_code: int):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def path_from_arg(raw: Any, base: Path | None = None) -> Path | None:
    """文件路径参数：支持 `@/path` 与裸路径、`~` 展开；相对路径按 base（缺省当前目录）解析。None/空 → None。"""
    if not raw:
        return None
    raw = str(raw)
    path = Path(raw[1:] if raw.startswith("@") else raw).expanduser()
    if base is not None and not path.is_absolute():
        path = base / path
    return path.resolve()


REVERSE_REF_PREFIX_RE = re.compile(r"\b(?:mq|mth|sql|sp|wf)_[a-z0-9_]+\b")

# 反向引用抽取的"非 code"停用项：种类名字面量（"sql_template" 会命中 sql_ 前缀）与裸前缀。
_KIND_WORD_STOP: frozenset[str] = frozenset({"sql_template", "system_prompt"})
_BARE_PREFIXES: frozenset[str] = frozenset({"mq_", "mth_", "sql_", "sp_", "wf_"})


def _extract_code_refs(text: str) -> set[str]:
    """从文本抽真正"像完整资产 code"的反向引用，排除：种类名字面量、裸前缀/残缺 token
    （尾部下划线，如 ``mq_ecom_``）、通配写法（token 后紧跟 ``*``，如 ``mq_ecom_*``）。
    供 broken_ref 与孤儿反查共用，避免把 prose/注释里的前缀说明误判成死引用。"""
    out: set[str] = set()
    for m in REVERSE_REF_PREFIX_RE.finditer(text or ""):
        tok = m.group(0)
        if tok in _KIND_WORD_STOP or tok in _BARE_PREFIXES or tok.endswith("_"):
            continue
        if text[m.end() : m.end() + 1] == "*":
            continue
        out.add(tok)
    return out


# 工作流 contract 的标准引用键：code 数组声明依赖的方法 / 指标（口径见 references/data-model.md）。
# 与后端 common/contract_refs.CONTRACT_REF_KEYS 保持一致——本 skill 独立分发，不能 import vangogh；
# 两份是否漂移由 tests/unit/test_contract_refs.py::test_audit_script_keys_match_server 卡住。
CONTRACT_REF_KEYS: dict[str, str] = {
    "depends_on_methods": "method",
    "depends_on_metrics": "metric",
}


def _contract_refs(contract: Any) -> dict[str, list[str]]:
    """{contract 键: [code, ...]}；只取非空字符串，形状不对的键当作空。"""
    out: dict[str, list[str]] = {}
    if not isinstance(contract, dict):
        return out
    for key in CONTRACT_REF_KEYS:
        refs = contract.get(key)
        if isinstance(refs, list):
            codes = list(dict.fromkeys(r for r in refs if isinstance(r, str) and r))
            if codes:
                out[key] = codes
    return out


# Jinja2 占位/控制构造。平台真实渲染器是 render_template（gateway/query_service.py），
# 其能力由下方 SUPPORTED_TEMPLATE_ENGINES 声明。这里的正则服务于两件事：
# (a) 抽 Jinja2 变量并入 placeholders，避免 param_unbound 把经 Jinja2 绑定的参数误判为
#     "未在正文出现"；
# (b) 在引擎尚未支持 Jinja2 时判定模板运行期不可渲染，以及判定标识符位置参数是否有
#     enum 白名单（见 audit_references 末段的三个模板检查）。
_JINJA_OUTPUT_RE = re.compile(r"\{\{-?\s*([A-Za-z_]\w*)")
_JINJA_FOR_RE = re.compile(r"\{%\s*for\s+(\w+(?:\s*,\s*\w+)*)\s+in\s+(.+?)\s*%\}")
_JINJA_IF_RE = re.compile(r"\{%\s*(?:if|elif)\s+(.+?)\s*%\}")
# 只取根标识符：负向后顾排除 `.attr` 属性访问（如 loop.last 里的 last）与标识符中段。
_IDENT_RE = re.compile(r"(?<![.\w])[A-Za-z_]\w*")
# 抽标识符前先剥掉字符串字面量：`{% if c != 'pay_month' %}` 里的 pay_month 是常量不是变量
_JINJA_STRING_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_JINJA_CONSTRUCT_RE = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)
# 裸位置参数的类型分流，与平台 template_render 的 _NUMERIC_TYPES 同判据
_NUMERIC_PARAM_TYPES = frozenset({"int", "integer", "number", "float"})
_NON_IDENT_PARAM_TYPES = frozenset({"bool", "boolean", "dict", "object", "list", "array"})

# 平台 sql_template 渲染能力的**本地默认声明**，下面模板检查的启停由它推导。
#   "named"  = `:name` 字面替换（历史实现，一直支持）
#   "jinja2" = Jinja2 沙箱渲染 + params_schema 驱动的参数绑定与标识符白名单
#
# ⚠️ 它**不反映运行期真实状态**：平台是否真在跑 Jinja2 还取决于生产 config.ini 的
# `template_render.jinja_enabled`（应急降级开关）。运维把开关关掉止血时，这份声明
# 不会自动跟随——那种时刻不要指望有人记得来改一个 skill 文件。
# 所以：本常量的用途是"平台代码是否具备该能力"的静态默认；要判断线上此刻的真实状态，
# 去后台看配置。若确认平台长期降级，把 "jinja2" 摘掉即可让 template_unrenderable
# 重新报出来（这条路径有 test_f3_* 覆盖，不是死代码）。
#
# 更深的做法是平台通过 /_introspect 暴露自己的渲染能力与 lint 结果、skill 去查
# （见 CHANGELOG 里记的后续项），届时这份常量退化为 API 不可用时的降级默认。
SUPPORTED_TEMPLATE_ENGINES: frozenset[str] = frozenset({"named", "jinja2"})
_JINJA2_SUPPORTED = "jinja2" in SUPPORTED_TEMPLATE_ENGINES

# jinja2 是**可选**依赖：装了就能多做一道语法校验，没装就静默跳过。
# 不能变成硬依赖——SKILL_INSTALL.md 的自检只装 pyyaml + httpx。
try:  # pragma: no cover - 取决于本机是否装了 jinja2
    from jinja2 import Environment as _JinjaEnv

    _JINJA_PARSER = _JinjaEnv().parse
except ImportError:  # pragma: no cover
    _JINJA_PARSER = None
# Jinja2 关键字 / 内建，不是模板参数；表达式里抽到要剔除（否则 `{% if not loop.last %}`
# 会把 not/loop 误当占位符，反过来触发 param_unbound 的 in_text_not_in_schema 误报）。
_JINJA_KEYWORDS: frozenset[str] = frozenset({
    "not", "and", "or", "is", "in", "if", "else", "elif", "for", "endfor", "endif",
    "true", "false", "none", "loop", "defined", "length", "default",
})


def _jinja_vars(text: str) -> set[str]:
    """抽 Jinja2 自由变量（需由 params 提供的）。剔除 for 循环迭代变量（``{% for v in xs %}``
    里的 ``v``，模板局部量）与 Jinja 关键字/内建，避免被误判为未绑定占位符。"""
    text = text or ""
    targets: set[str] = set()
    out: set[str] = set()
    for m in _JINJA_OUTPUT_RE.finditer(text):
        out.add(m.group(1))
    for m in _JINJA_FOR_RE.finditer(text):
        targets.update(t.strip() for t in m.group(1).split(","))
        out.update(_IDENT_RE.findall(_JINJA_STRING_RE.sub("", m.group(2))))  # 循环源表达式里的变量
    for m in _JINJA_IF_RE.finditer(text):
        out.update(_IDENT_RE.findall(_JINJA_STRING_RE.sub("", m.group(1))))  # if/elif 条件里的变量
    return out - targets - _JINJA_KEYWORDS


# ---- param_unbound 的字段表与提取器 ----------------------------------------
# 每个 kind 声明"参数字段"以及该字段**真实的**参数绑定形态。只有平台/客户端真会按该
# 形态绑定的字段才进检查，否则必然整批误报：
#
#   * sql_template.sql —— gateway 的 render_template（common/template_render.py）
#     两种模式互斥：含 Jinja 定界符只认 Jinja2 变量，否则 legacy 只认 `:name`（注释除外）。
#     legacy 下的 `{name}` / `%(name)s` 平台不替换，单独报 placeholder_unsupported。
#
#   * method.script_example —— **它不是模板**。客户端 vangogh_run_method._compose_source
#     （plugins/_shared/vangogh_run_method.py）在脚本头部注入 `params = {...}` 字典，脚本用
#     params["x"] / params.get("x") 读取。所以它既不认 {name}（Python f-string
#     `f"{y} ~ C({subgroup})"` 会被整批误抽——这是线上两条误报的元凶），也不认 :name
#     （Python 的 {'k': v} 字典字面量与 a[i:j] 切片同样会被误抽）。
#
# workflow / table_doc 不进这个检查（它们没有参数绑定机制）。
_BRACE_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_PYFORMAT_PARAM_RE = re.compile(r"%\(([a-zA-Z_][a-zA-Z0-9_]*)\)s")

# sql_template 的模式判定与 legacy 占位符，与平台 template_render 同判据：
# 含 `{{` / `{%` / `{#` 即整篇走 Jinja2，否则走 legacy——legacy **只替换 `:name`**，
# `{name}` / `%(name)s` 原样残留进 SQL（`dt = '{data_date}'` 恒 0 行，静默错误）。
# 负向后顾排除 `::DATE` 这类类型转换。
_SQL_JINJA_DELIM_RE = re.compile(r"\{\{|\{%|\{#")
_SQL_LEGACY_PARAM_RE = re.compile(r"(?<!:):([A-Za-z_]\w*)")
# legacy 模板先剥注释再抽：注释里的 `:name` 是说明文字（如「`:name` 表达不了 IN 展开」）
_SQL_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)

# 负向后顾排除 `.` 与 word 字符：必须挡掉 `m.params["_D"]` 这类**属性访问**。
# 现网两个方法脚本里的 params 全是 statsmodels 拟合结果的 m.params（模型系数 Series），
# 不是注入的参数字典——不排除属性访问就会把 _D / _tD 当成未声明参数报出来。
_PARAMS_DICT_RE = re.compile(
    r"(?<![.\w])params\s*(?:\[\s*['\"]([A-Za-z_]\w*)['\"]\s*\]"
    r"|\.get\(\s*['\"]([A-Za-z_]\w*)['\"])"
)
_PARAMS_TOKEN_RE = re.compile(r"(?<![.\w])params\b")


def _schema_specs(schema: Any) -> dict[str, dict[str, Any]]:
    """params_schema → {参数名: 该参数的 spec}。

    三种历史形态都要认（否则 dict 形态的模板会让下游以为"一个参数都没声明"）：
      * list of dict —— 当前平台形态，取每项的 name
      * dict with "properties" —— JSON Schema 形态
      * 裸 dict —— 顶层键即参数名（此形态拿不到 spec，值填空 dict）
    """
    if isinstance(schema, list):
        return {
            str(item["name"]): item
            for item in schema
            if isinstance(item, dict) and item.get("name")
        }
    if isinstance(schema, dict):
        props = schema.get("properties")
        if isinstance(props, dict):
            return {str(k): (v if isinstance(v, dict) else {}) for k, v in props.items()}
        return {str(k): (v if isinstance(v, dict) else {}) for k, v in schema.items()}
    return {}


def _classify_bare_params(
    sql: str, specs: dict[str, dict[str, Any]]
) -> tuple[set[str], set[str], dict[str, str]]:
    """无引号 ``{{ x }}`` 的分流，与平台 ``template_render.lint_template`` 同判据。

    返回 (标识符参数, 引号内外混用的数值参数, 非标识符类型参数 → 类型)：
    数值类型无引号时按数值输出（平台自带分隔），但同一参数不得引号内外混用（R9）；
    bool / 对象 / 直接输出的数组一旦传值渲染必被拒；其余当列名走白名单。标识符参数要把
    ``{% for c in cols %}{{ c }}`` 里裸出现的循环变量**回溯到迭代源** cols，否则最危险的
    那个参数（group_by_cols）会整个漏检。一致性由 tests/unit/test_param_validation_parity.py
    钉住。
    """
    loop_src: dict[str, str] = {}
    for m in _JINJA_FOR_RE.finditer(sql):
        targets = [t.strip() for t in m.group(1).split(",")]
        roots = _IDENT_RE.findall(m.group(2))
        if targets and roots:
            for t in targets:
                loop_src[t] = roots[0]
    bare: set[str] = set()
    quoted: set[str] = set()
    bare_numeric: set[str] = set()
    bad_type: dict[str, str] = {}
    for m in _JINJA_OUTPUT_RE.finditer(sql):
        name = m.group(1)
        # 只 peek 前后各一个字符，不要 sql[:start] / sql[end:] 拷两份全串
        close = sql.find("}}", m.end())
        prev_ch = sql[m.start() - 1 : m.start()]
        next_ch = sql[close + 2 : close + 3] if close != -1 else ""
        if prev_ch == "'" and next_ch == "'":
            quoted.add(name)
            continue
        if name in loop_src:
            bare.add(loop_src[name])
            continue
        ptype = str((specs.get(name) or {}).get("type") or "string").lower()
        if ptype in _NUMERIC_PARAM_TYPES:
            bare_numeric.add(name)
        elif ptype in _NON_IDENT_PARAM_TYPES:
            bad_type.setdefault(name, ptype)
        else:
            bare.add(name)
    return bare - _JINJA_KEYWORDS, bare_numeric & quoted, bad_type


def _sql_template_vars(text: str) -> set[str]:
    """按平台真实渲染模式抽 sql_template 占位符：Jinja 模式只认 Jinja 变量，legacy 只认 `:name`。"""
    text = text or ""
    if _SQL_JINJA_DELIM_RE.search(text):
        return _jinja_vars(text)
    return set(_SQL_LEGACY_PARAM_RE.findall(_SQL_COMMENT_RE.sub("", text)))


def _sql_legacy_unsupported_vars(text: str) -> set[str]:
    """legacy 模板里平台不会替换的 `{name}` / `%(name)s`（注释除外）；Jinja 模板返回空集。"""
    text = text or ""
    if _SQL_JINJA_DELIM_RE.search(text):
        return set()
    body = _SQL_COMMENT_RE.sub("", text)
    return set(_BRACE_PARAM_RE.findall(body)) | set(_PYFORMAT_PARAM_RE.findall(body))


def _params_dict_vars(text: str) -> set[str]:
    """抽 params["x"] / params.get("x") 两种字典读取形态。"""
    return {a or b for a, b in _PARAMS_DICT_RE.findall(text or "")}


PLACEHOLDER_FIELDS: dict[str, tuple[str, tuple[Callable[[str], set[str]], ...]]] = {
    "sql_template": ("sql", (_sql_template_vars,)),
    "method": ("script_example", (_params_dict_vars,)),
}

# 内容卫生扫描默认 replacement：未在 pattern 内显式指定时落在这。
DEFAULT_REPLACEMENTS: dict[str, str] = {
    "external_link": "<URL>",
    "local_path": "<LOCAL_PATH>",
    "env_hardcode": "<HOST>",
    "pii": "***",
    "local_info": "<ROLE>",
}

# SQL 归一化：与 references/sql-normalization.md 思路一致——删 src_db. 前缀、删注释、合并空白、保留语义关键字（小写化）。
_SQL_COMMENT_BLOCK_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_SQL_COMMENT_LINE_RE = re.compile(r"--[^\n]*")
_WS_RE = re.compile(r"\s+")
_VANGOGH_PREFIX_RE = re.compile(r"\bsrc_db\.")


# ---------------- helpers ----------------

def load_audit_patterns(path: Path | None) -> list[dict[str, Any]]:
    """读 audit_patterns.yaml；缺省落到 scripts/audit_patterns.yaml。返回 pattern 列表（已预编译）。"""
    patterns: list[dict[str, Any]] = []
    for item in _load_yaml_section(path, "audit_patterns.yaml", "patterns"):
        if not item.get("regex") or not item.get("name") or not item.get("category"):
            continue
        try:
            compiled = re.compile(item["regex"])
        except re.error:
            continue
        patterns.append({
            "name": item["name"],
            "category": item["category"],
            "regex": compiled,
            "description": item.get("description", ""),
            "replacement": item.get("replacement") or DEFAULT_REPLACEMENTS.get(item["category"], "<REDACTED>"),
            "severity": item.get("severity") or "warn",
        })
    return patterns



def _allowlist_key(
    kind: str, category: str, layer: str | None, members: Iterable[str]
) -> tuple[str, str, str | None, tuple[str, ...]]:
    """白名单条目与 finding 的匹配键。

    刻意**不用** finding_id：那是 kind:code:category:evidence 的摘要，而 evidence 里带着
    similarity score——阈值一调或文本轻改，id 就漂，白名单静默失效。语义元组稳定得多。
    """
    return (kind, category, layer, tuple(sorted(members)))


def _load_yaml_section(
    path: Path | None, default_filename: str, section: str
) -> list[dict[str, Any]]:
    """读 scripts/ 下的配置 YAML，取出某个顶层 section 的条目列表。

    audit_patterns.yaml 与 audit_duplicates_allowlist.yaml 共用这套容错口径
    （文件不存在 → 空；section 缺失 → 空；非 dict 条目 → 跳过）。两个 loader 各写
    一份的风险是口径漂移：一个改成 raise、另一个没改，运营就会遇到"模式表写错会报错、
    白名单写错静默失效"这种毫无道理的不一致，而白名单静默失效的代价更高
    （重复资产被无声抑制）。
    """
    if path is None:
        path = _SCRIPTS_DIR / default_filename
    if not path.exists():
        return []
    raw = yaml.safe_load(path.read_text("utf-8")) or {}
    return [item for item in (raw.get(section) or []) if isinstance(item, dict)]


def load_duplicate_allowlist(path: Path | None) -> dict[tuple, dict[str, Any]]:
    """读重复对白名单；缺省落到 scripts/audit_duplicates_allowlist.yaml。

    条目形如：
        - kind: sql_template
          members: [code_a, code_b]
          layer: L3_manifest_co_occurrence   # 可省，省略即"任意层命中都抑制"
          reason: ...                        # 必填，白名单没有理由就是黑洞
          reviewed_by: ... / reviewed_at: ...
          expires_at: 2027-01-01             # 可省；过期后重新报出来，防永久化
    """
    out: dict[tuple, dict[str, Any]] = {}
    today = _dt.date.today()
    for item in _load_yaml_section(path, "audit_duplicates_allowlist.yaml", "allowlist"):
        kind = item.get("kind")
        members = item.get("members")
        if not kind or not isinstance(members, list) or len(members) < 2:
            continue
        expires = item.get("expires_at")
        if expires:
            try:
                if _dt.date.fromisoformat(str(expires)) < today:
                    continue  # 已过期：让 finding 重新浮出来复核
            except ValueError:
                pass  # 日期写坏了按未过期处理，不因格式问题静默放行
        category = item.get("category") or "duplicate"
        layer = item.get("layer")
        members_s = [str(m) for m in members]
        # 只按条目自己声明的 layer 登记。**不要**再额外登记一个 layer=None 的通配键：
        # 查表侧（_apply_duplicate_allowlist）已经做了"精确键 → None 键"两级回退，
        # 两边都做会让 `layer:` 字段彻底失效——一条 layer: L3 的条目会连 L1/L2/L4 的
        # finding 一起抑制，而运营以为自己只放行了 L3。
        out[_allowlist_key(kind, category, layer, members_s)] = item
    return out


def _finding_members(f: dict[str, Any]) -> tuple[str, ...]:
    """从 duplicate finding 里还原"这一对/一组是谁"。

    三层的成员编码各不相同，必须集中处理——散在调用点各写一遍必然漏掉某一层：
      * L1（name/code 别名）：code 是逗号连接的多个 code
      * L2/L3（字段相似 / manifest 共现）：code 是 "a ~ b"
      * L4（跨 kind 错位）：code 是单个 method/workflow code，对手方在
        evidence[0].overlaps_with.code
    """
    code = f.get("code") or ""
    members: set[str] = set()
    if " ~ " in code:
        members.update(part.strip() for part in code.split("~"))
    elif "," in code:
        members.update(part.strip() for part in code.split(","))
    else:
        members.add(code.strip())
    for ev in f.get("evidence") or []:
        ow = ev.get("overlaps_with") if isinstance(ev, dict) else None
        if isinstance(ow, dict) and ow.get("code"):
            members.add(str(ow["code"]).strip())
    return tuple(sorted(m for m in members if m))


def _apply_duplicate_allowlist(
    findings: list[dict[str, Any]], allowlist: dict[tuple, dict[str, Any]]
) -> list[dict[str, Any]]:
    """命中白名单的 finding **降级而不删除**。

    降级为 severity=info + category=duplicate_allowlisted，保留原 layer 与 evidence。
    这样 summary 的 by_category 会显式给出被抑制条数，运营看得到"这条是谁在什么时候
    放行的"——白名单不会退化成一个静默黑洞。
    """
    if not allowlist:
        return findings
    out: list[dict[str, Any]] = []
    for f in findings:
        layer = (f.get("suggestion") or {}).get("layer")
        members = _finding_members(f)
        hit = allowlist.get(
            _allowlist_key(f.get("kind", ""), f.get("category", ""), layer, members)
        ) or allowlist.get(
            _allowlist_key(f.get("kind", ""), f.get("category", ""), None, members)
        )
        if not hit:
            out.append(f)
            continue
        downgraded = dict(f)
        downgraded["category"] = "duplicate_allowlisted"
        downgraded["severity"] = "info"
        downgraded["suggestion"] = {
            **(f.get("suggestion") or {}),
            "action": "ignore",
            "allowlist_reason": hit.get("reason", ""),
            "allowlist_reviewed_by": hit.get("reviewed_by", ""),
            "allowlist_reviewed_at": str(hit.get("reviewed_at", "")),
            "next_command": (
                "已人工评估为刻意共存、非重复（见 allowlist_reason）。无需处置；"
                "若判断已不成立，从 scripts/audit_duplicates_allowlist.yaml 删除该条目。"
            ),
        }
        out.append(downgraded)
    return out


def normalize_sql(text: str) -> str:
    if not text:
        return ""
    t = _SQL_COMMENT_BLOCK_RE.sub(" ", text)
    t = _SQL_COMMENT_LINE_RE.sub(" ", t)
    t = _VANGOGH_PREFIX_RE.sub("", t)
    t = _WS_RE.sub(" ", t).strip().lower()
    return t


def normalize_text(text: str) -> str:
    if not text:
        return ""
    return _WS_RE.sub(" ", text).strip().lower()


def normalize_identifier(s: str) -> str:
    """把 name/code 归一化用于 L1 别名聚类：小写、去标点、合并空白、去尾复数 s。"""
    if not s:
        return ""
    t = re.sub(r"[\s_\-./,:;'\"`()\[\]]+", "", s.lower())
    if t.endswith("s") and len(t) > 3:
        t = t[:-1]
    return t


def _shingles(x: str, k: int = 4) -> set[str]:
    if not x:
        return set()
    if len(x) <= k:
        return {x}
    return {x[i : i + k] for i in range(len(x) - k + 1)}


def _jaccard_sets(sa: set[str], sb: set[str]) -> float:
    if not sa or not sb:
        return 0.0
    union = len(sa | sb)
    return len(sa & sb) / union if union else 0.0


def token_shingle_jaccard(a: str, b: str, k: int = 4) -> float:
    a = (a or "").strip().lower()
    b = (b or "").strip().lower()
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return _jaccard_sets(_shingles(a, k), _shingles(b, k))


def _token_diff_snippet(a: str, b: str, limit: int = 280) -> str:
    """只保留两段归一化文本的差异 token 串，便于人眼一眼看出差异是否实质。"""
    aw, bw = a.split(), b.split()
    sm = difflib.SequenceMatcher(None, aw, bw)
    parts: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete") and i1 < i2:
            parts.append("- " + " ".join(aw[i1:i2]))
        if tag in ("replace", "insert") and j1 < j2:
            parts.append("+ " + " ".join(bw[j1:j2]))
    return "\n".join(parts)[:limit]


def _digest(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:10]


def _unified_diff(a: str, b: str, label: str) -> str:
    diff = difflib.unified_diff(
        (a or "").splitlines(keepends=False),
        (b or "").splitlines(keepends=False),
        fromfile=f"{label} (original)",
        tofile=f"{label} (sanitized)",
        lineterm="",
        n=2,
    )
    return "\n".join(diff)


# 成对引号：命中落在引号内的"局部信息"（如示例用户话术）应豁免，避免误清洗。
_QUOTE_PAIR_RE = re.compile(r"「[^」]*」|“[^”]*”|‘[^’]*’|\"[^\"]*\"|'[^']*'")


def _quoted_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _QUOTE_PAIR_RE.finditer(text or "")]


def sanitize_text(
    text: str,
    patterns: list[dict[str, Any]],
    skip: Callable[[dict[str, Any], int, int], bool] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """按 pattern 表替换文本；返回 (sanitized, hits)。

    skip(pattern, start, end)->bool 为可选钩子：返回 True 的命中既不替换也不记入 hits，
    原文原样保留（用于上下文豁免，如引号内示例话术、角色自身 system_prompt 第一人称）。"""
    if not text or not patterns:
        return text or "", []
    hits: list[dict[str, Any]] = []
    sanitized = text
    for p in patterns:
        new_chunks: list[str] = []
        last = 0
        for m in p["regex"].finditer(sanitized):
            if skip is not None and skip(p, m.start(), m.end()):
                continue
            new_chunks.append(sanitized[last : m.start()])
            new_chunks.append(p["replacement"])
            hits.append({
                "pattern": p["name"],
                "category": p["category"],
                "severity": p["severity"],
                "snippet": sanitized[m.start() : m.end()],
                "span": [m.start(), m.end()],
                "description": p["description"],
            })
            last = m.end()
        if hits and last > 0:
            new_chunks.append(sanitized[last:])
            sanitized = "".join(new_chunks)
    return sanitized, hits


def cleanup_breaks_asset(original: str, sanitized: str) -> bool:
    """字符删除率 ≥ 0.7 或清洗后为空，即认为资产已失效。"""
    o = original or ""
    s = sanitized or ""
    if not o:
        return False
    if not s.strip():
        return True
    removed = max(0, len(o) - len(s))
    return (removed / len(o)) >= 0.7


# ---------------- finding shape ----------------

def make_finding(
    *,
    kind: str,
    code: str,
    category: str,
    severity: str = "warn",
    evidence: list[dict[str, Any]] | None = None,
    affected_role_packs: list[str] | None = None,
    suggestion: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    fid = _digest(f"{kind}:{code}:{category}:{json.dumps(evidence or [], sort_keys=True, default=str)}")
    out = {
        "finding_id": fid,
        "kind": kind,
        "code": code,
        "category": category,
        "severity": severity,
        "evidence": evidence or [],
        "affected_role_packs": affected_role_packs or [],
        "suggestion": suggestion or {},
    }
    if extra:
        out.update(extra)
    return out


# ---------------- data loaders（薄壳，避免与 vangogh_admin.py 内私有函数耦合）----------------

# kind → admin 列表路由；detail 为 f"{path}/{id}"（table_doc 用表名）。
_SCRIPTS_DIR = Path(__file__).resolve().parent
ASSET_KINDS = ("metric", "method", "sql_template", "system_prompt", "workflow", "table_doc")
ASSET_PATHS: dict[str, str] = {
    "metric": "/metrics",
    "method": "/methods",
    "sql_template": "/sql-templates",
    "system_prompt": "/system-prompts",
    "workflow": "/workflows",
    "table_doc": "/tables",
}


def _list_assets(request_get, kind: str) -> list[dict[str, Any]]:
    return request_get(ASSET_PATHS[kind]) or []


def _get_asset_detail(request_get, kind: str, row: dict[str, Any]) -> dict[str, Any]:
    """拉 detail；table_doc 用 name，其他用 id。返回的 dict 至少含 row 原有字段 + payload 文本字段。"""
    if kind == "table_doc":
        name = row.get("table_name") or row.get("name")
        return request_get(f"/tables/{name}") or row
    if not row.get("id"):
        return row
    return request_get(f"{ASSET_PATHS[kind]}/{row['id']}") or row


def _role_pack_versions_to_audit(request_get) -> list[dict[str, Any]]:
    """枚举所有 role_pack 的 released + current_version + draft，调 manifest 用。"""
    out: list[dict[str, Any]] = []
    rps = request_get("/role-packs") or []
    for rp in rps:
        code = rp.get("code")
        if not code:
            continue
        detail = request_get(f"/role-packs/{code}") or {}
        for v in detail.get("versions", []) or []:
            out.append({
                "role_code": code,
                "version": v.get("version"),
                "status": v.get("status"),
                "is_current": (v.get("version") == detail.get("current_version")),
            })
    return out


def _load_manifest(request_get, role_code: str, version: str) -> dict[str, Any]:
    return request_get(f"/role-packs/{role_code}/versions/{version}/manifest") or {}


# manifest 里不同资产的引用形态不统一：metric/method/workflow 既有扁平 <kind>_codes，
# 也有字典列表（methods/workflows）；sql_template 只有字典列表 sql_templates（无 sql_template_codes）。
# 每个 kind 映射到 (扁平码表键, 字典列表键)，helper 同时吃两种形态取 code/id，避免调用点各写一份再踩坑。
_MANIFEST_KEYS: dict[str, tuple[str, str]] = {
    "metric": ("metric_codes", "metrics"),
    "method": ("method_codes", "methods"),
    "sql_template": ("sql_template_codes", "sql_templates"),
    "workflow": ("workflow_codes", "workflows"),
}


def _manifest_items(manifest: dict[str, Any], kind: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """manifest 字典列表里某类资产的 (code, 条目)。"""
    _, list_key = _MANIFEST_KEYS.get(kind, ("", ""))
    for item in manifest.get(list_key, []) or []:
        if isinstance(item, dict):
            ident = item.get("id") or item.get("code")
            if ident:
                yield ident, item


def _manifest_codes(manifest: dict[str, Any], kind: str) -> set[str]:
    code_key, _ = _MANIFEST_KEYS.get(kind, ("", ""))
    out: set[str] = set(manifest.get(code_key, []) or [])
    out.update(ident for ident, _ in _manifest_items(manifest, kind))
    return out


# ---------------- audit: duplicates ----------------

def audit_duplicates(
    request_get,
    kinds: list[str],
    similarity: float = 0.75,
    allowlist_path: Path | None = None,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []

    # 把每类资产 + 关键文本字段先全部拉出来（list 接口含 code/name；detail 才有正文）。
    assets_by_kind: dict[str, list[dict[str, Any]]] = {}
    for k in kinds:
        rows = _list_assets(request_get, k)
        assets_by_kind[k] = [_get_asset_detail(request_get, k, r) for r in rows]

    # ---- L1：name / code 别名（同 kind 内）----
    for k, rows in assets_by_kind.items():
        clusters: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            keys = []
            for field in ("name", "code", "table_name"):
                val = r.get(field)
                if val:
                    keys.append(normalize_identifier(val))
            for nkey in set(keys):
                if not nkey:
                    continue
                clusters.setdefault(nkey, []).append(r)
        # 同 kind 下同一组成员可能因 name+code 同时命中触发两次——按 member id 去重
        seen_member_sets: set[frozenset] = set()
        for nkey, group in clusters.items():
            if len(group) < 2:
                continue
            member_ids = frozenset((g.get("id"), g.get("code") or g.get("table_name")) for g in group)
            if member_ids in seen_member_sets:
                continue
            seen_member_sets.add(member_ids)
            findings.append(make_finding(
                kind=k,
                code=",".join(sorted({(g.get("code") or g.get("table_name") or "?") for g in group})),
                category="duplicate",
                severity="error",
                evidence=[
                    {
                        "field": "name_or_code_alias",
                        "snippet": nkey,
                        "members": [
                            {"code": g.get("code") or g.get("table_name"), "name": g.get("name")} for g in group
                        ],
                    }
                ],
                suggestion={
                    "action": "merge",
                    "layer": "Lv1_alias",
                    "next_command": (
                        "先 `inventory detail` 比对受影响资产，确认主备后用 "
                        "`propose new --target-kind " + k + " --target-code <主> --kind update` 把保留方更新到最终版本，"
                        "并发起 `target_kind=" + k + "` kind=update 的归档提案（payload.enabled=false）下线被合并的副本"
                    ),
                    "cleanup_breaks_asset": False,
                },
            ))

    # ---- L2：字段语义相似（同 kind 内成对）----
    for k, rows in assets_by_kind.items():
        fields = TEXT_FIELDS.get(k, ())
        if not fields:
            continue
        # 每个 row 抽一份归一化文本——SQL 字段走 sql 归一化，其它走 normalize_text
        # kind 以默认参数绑定，避免闭包晚绑定（每轮 k 不同）。
        def _norm_for(field: str, val: str, kind: str = k) -> str:
            if field in ("sql", "script_example") or (kind == "sql_template" and field == "sql"):
                return normalize_sql(val)
            if kind == "workflow" and field == "workflow_md":
                return normalize_text(val)
            return normalize_text(val)

        # 每个资产的归一化文本 + shingle 集合各算一次，供骨架统计与两两比对复用（避免 O(n²) 重算）。
        cached: list[tuple[dict[str, Any], dict[str, str], dict[str, set[str]]]] = []
        for r in rows:
            field_norms: dict[str, str] = {}
            field_shingles: dict[str, set[str]] = {}
            for f in fields:
                val = r.get(f)
                if isinstance(val, str) and len(val.strip()) >= 24:
                    norm = _norm_for(f, val)
                    field_norms[f] = norm
                    field_shingles[f] = _shingles(norm)
            if field_norms:
                cached.append((r, field_norms, field_shingles))

        # 同 kind 内被 ≥3 个资产共享的 shingle 视作"模板骨架"，比对前扣除——指标族（仅"首课/4课"
        # 等末位词不同）、双口径 SQL（仅 term 字段不同）扣掉骨架后落到阈值下，不再误报；
        # 文本几乎全同的真重复仍由下方 a==b 短路命中，永不漏报。
        boilerplate: dict[str, set[str]] = {}
        if len(cached) >= 3:
            for f in fields:
                freq: dict[str, int] = {}
                for _r, _fn, fs in cached:
                    for sh in fs.get(f, ()):
                        freq[sh] = freq.get(sh, 0) + 1
                boilerplate[f] = {sh for sh, c in freq.items() if c >= 3}

        for i in range(len(cached)):
            a_row, a_norms, a_sh = cached[i]
            for j in range(i + 1, len(cached)):
                b_row, b_norms, b_sh = cached[j]
                shared = set(a_norms) & set(b_norms)
                best_field, best_score = None, 0.0
                for f in shared:
                    if a_norms[f] == b_norms[f]:
                        s = 1.0
                    else:
                        common = boilerplate.get(f, set())
                        s = _jaccard_sets(a_sh[f] - common, b_sh[f] - common)
                    if s > best_score:
                        best_field, best_score = f, s
                if best_field and best_score >= similarity:
                    a_code = a_row.get("code") or a_row.get("table_name")
                    b_code = b_row.get("code") or b_row.get("table_name")
                    findings.append(make_finding(
                        kind=k,
                        code=f"{a_code} ~ {b_code}",
                        category="duplicate",
                        severity="warn",
                        evidence=[{
                            "field": best_field,
                            "score": round(best_score, 3),
                            "a": {"code": a_code, "name": a_row.get("name")},
                            "b": {"code": b_code, "name": b_row.get("name")},
                            "diff_snippet": _token_diff_snippet(
                                a_norms[best_field], b_norms[best_field]
                            ),
                        }],
                        suggestion={
                            "action": "merge",
                            "layer": "L2_field_similarity",
                            "next_command": "候选对——请 LLM 通读两侧 payload 后再决定合并方向，确认后再走 propose 更新",
                            "cleanup_breaks_asset": False,
                        },
                    ))

    # ---- L3：manifest 共现（在 L2 候选基础上提权）----
    l2_pairs = {
        (f["kind"], frozenset(s.strip() for s in f["code"].split("~"))): f
        for f in findings
        if f["category"] == "duplicate"
        and "~" in f["code"]
        and f["suggestion"].get("layer") == "L2_field_similarity"
    }
    if l2_pairs:
        for rpv in _role_pack_versions_to_audit(request_get):
            manifest = _load_manifest(request_get, rpv["role_code"], rpv["version"])
            code_lists = {
                kind: _manifest_codes(manifest, kind)
                for kind in ("metric", "method", "sql_template", "workflow")
            }
            for (k, pair), finding in l2_pairs.items():
                if k not in code_lists:
                    continue
                present = code_lists[k] & set(pair)
                if len(present) >= 2:
                    finding["severity"] = "error"
                    rp_tag = f"{rpv['role_code']}@{rpv['version']}({rpv['status']})"
                    if rp_tag not in finding["affected_role_packs"]:
                        finding["affected_role_packs"].append(rp_tag)
                    finding["suggestion"]["layer"] = "L3_manifest_co_occurrence"
                    finding["suggestion"]["next_command"] = (
                        "同 manifest 出现高相似对——优先合并；合并后须用 `propose new --target-kind role_pack_version "
                        "--role-code " + rpv["role_code"] + " --version <新版本> ...` 推一版去掉副本"
                    )

    # ---- L4：跨 kind 错位（method.script_example / workflow_md 内嵌 SQL vs sql_template.sql）----
    sql_templates = assets_by_kind.get("sql_template", [])
    sql_index = []
    for r in sql_templates:
        n = normalize_sql(r.get("sql") or "")
        if n:
            sql_index.append((r, n))

    # method.script_example
    for r in assets_by_kind.get("method", []):
        script = r.get("script_example") or ""
        # 抽 SQL fenced block 或裸 SELECT 段
        chunks = re.findall(r"```sql\s+(.*?)```", script, re.DOTALL | re.IGNORECASE)
        if not chunks:
            m = re.search(r"(SELECT[\s\S]{20,})", script, re.IGNORECASE)
            if m:
                chunks = [m.group(1)]
        for c in chunks:
            cn = normalize_sql(c)
            if len(cn) < 24:
                continue
            for tpl, tpl_norm in sql_index:
                s = token_shingle_jaccard(cn, tpl_norm)
                if s >= similarity:
                    findings.append(make_finding(
                        kind="method",
                        code=r.get("code") or "?",
                        category="duplicate",
                        severity="warn",
                        evidence=[{
                            "field": "script_example",
                            "score": round(s, 3),
                            "overlaps_with": {"kind": "sql_template", "code": tpl.get("code")},
                        }],
                        suggestion={
                            "action": "merge",
                            "layer": "L4_cross_kind",
                            "next_command": (
                                "method 内嵌 SQL 与 sql_template `" + (tpl.get("code") or "?") + "` 高度重合——建议"
                                "在 method.script_example 中改为引用该 sql_template，删除内嵌 SQL；走 "
                                "`propose new --target-kind method --target-code " + (r.get("code") or "?") + " --kind update`"
                            ),
                            "cleanup_breaks_asset": False,
                        },
                    ))
                    break

    # workflow_md fenced sql
    for r in assets_by_kind.get("workflow", []):
        wf = r.get("workflow_md") or ""
        chunks = re.findall(r"```sql\s+(.*?)```", wf, re.DOTALL | re.IGNORECASE)
        for c in chunks:
            cn = normalize_sql(c)
            if len(cn) < 24:
                continue
            for tpl, tpl_norm in sql_index:
                s = token_shingle_jaccard(cn, tpl_norm)
                if s >= similarity:
                    findings.append(make_finding(
                        kind="workflow",
                        code=r.get("code") or "?",
                        category="duplicate",
                        severity="warn",
                        evidence=[{
                            "field": "workflow_md",
                            "score": round(s, 3),
                            "overlaps_with": {"kind": "sql_template", "code": tpl.get("code")},
                        }],
                        suggestion={
                            "action": "merge",
                            "layer": "L4_cross_kind",
                            "next_command": (
                                "workflow 内嵌 SQL 与 sql_template `" + (tpl.get("code") or "?") + "` 高度重合——"
                                "在 workflow_md 中改为「调用 sql_template " + (tpl.get("code") or "?") + "」的引用方式，"
                                "并走 `propose new --target-kind workflow --target-code " + (r.get("code") or "?") + " --kind update`"
                            ),
                            "cleanup_breaks_asset": False,
                        },
                    ))
                    break

    # 白名单过滤放在最后：必须晚于 L3 提权（L2 候选对同时出现在某 manifest 时会被提到
    # error），否则被抑制的条目仍会以 error 冒出来。
    return _apply_duplicate_allowlist(findings, load_duplicate_allowlist(allowlist_path))


# ---------------- audit: references ----------------

def audit_references(
    request_get,
    kinds: list[str],
    show_orphaned: bool = False,
    show_broken: bool = False,
    show_stale: bool = True,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []

    assets_by_kind: dict[str, list[dict[str, Any]]] = {}
    for k in kinds:
        rows = _list_assets(request_get, k)
        assets_by_kind[k] = [_get_asset_detail(request_get, k, r) for r in rows]

    # 收所有 role_pack version + manifest（用一次缓存避免重复请求）
    rpvs = _role_pack_versions_to_audit(request_get)
    manifest_cache: dict[tuple[str, str], dict[str, Any]] = {}
    for rpv in rpvs:
        manifest_cache[(rpv["role_code"], rpv["version"])] = _load_manifest(
            request_get, rpv["role_code"], rpv["version"]
        )

    # ---- stale_ref 复用（list 接口已带 stale_ref_count）----
    for k, rows in assets_by_kind.items():
        for r in rows if show_stale else ():
            n = r.get("stale_ref_count", 0) or 0
            if n > 0:
                refs = []
                for ref in (r.get("references") or []):
                    refs.append(
                        f"{ref.get('role_pack_code', '?')}@{ref.get('version', '?')}"
                        f"(stale={ref.get('stale_count', 0)})"
                    )
                findings.append(make_finding(
                    kind=k,
                    code=r.get("code") or r.get("table_name") or "?",
                    category="stale_ref",
                    severity="info",
                    evidence=[{"field": "stale_ref_count", "value": n, "references": refs}],
                    suggestion={
                        "action": "manual",
                        "next_command": "由运营决定是否重组角色包；本 skill 不自动 compose",
                        "cleanup_breaks_asset": False,
                    },
                ))

    # ---- 正向被引用集（manifest_codes）----
    referenced_by_manifest: dict[str, set[str]] = {
        "metric": set(),
        "method": set(),
        "sql_template": set(),
        "workflow": set(),
        "system_prompt": set(),
        "table_doc": set(),
    }
    for (_role_code, _version), manifest in manifest_cache.items():
        referenced_by_manifest["metric"].update(_manifest_codes(manifest, "metric"))
        referenced_by_manifest["method"].update(_manifest_codes(manifest, "method"))
        referenced_by_manifest["sql_template"].update(_manifest_codes(manifest, "sql_template"))
        referenced_by_manifest["workflow"].update(_manifest_codes(manifest, "workflow"))
        sp = manifest.get("system_prompt_code")
        if sp:
            referenced_by_manifest["system_prompt"].add(sp)
        for acl in (manifest.get("table_acl") or []):
            if acl.get("table_name"):
                referenced_by_manifest["table_doc"].add(acl["table_name"])

    # 收所有资产代码用于 broken_ref 反查
    existing_codes: dict[str, set[str]] = {}
    for k, rows in assets_by_kind.items():
        if k == "table_doc":
            existing_codes[k] = {r.get("table_name") for r in rows if r.get("table_name")}
        else:
            existing_codes[k] = {r.get("code") for r in rows if r.get("code")}
    all_codes_flat = set().union(*existing_codes.values())

    # ---- 孤儿检测 ----
    if show_orphaned:
        # 文本反向引用集合：把每个资产文本字段里出现的资产代码 token 都收一份
        text_mentioned: set[str] = set()
        for k, rows in assets_by_kind.items():
            for r in rows:
                for f in TEXT_FIELDS.get(k, ()):
                    val = r.get(f)
                    if isinstance(val, str):
                        text_mentioned.update(_extract_code_refs(val))
                # contract 标准键声明的依赖同样算被引用（只写在 contract、正文没提的方法不该判孤儿）
                if k == "workflow":
                    for codes in _contract_refs(r.get("contract")).values():
                        text_mentioned.update(codes)

        for k, rows in assets_by_kind.items():
            for r in rows:
                code = r.get("code") or r.get("table_name")
                if not code:
                    continue
                if code in referenced_by_manifest.get(k, set()):
                    continue
                if code in text_mentioned:
                    continue
                # system_prompt 与 role_pack 1:1 绑定，命名形如 <role>__system_prompt——
                # 即使不出现在 manifest 也不能算孤儿（manifest 走 system_prompt_code 字段，上面已收集）。
                if k == "system_prompt" and code.endswith(SYSTEM_PROMPT_SUFFIX):
                    continue
                findings.append(make_finding(
                    kind=k,
                    code=code,
                    category="orphan",
                    severity="info",
                    evidence=[{"field": "manifest_references", "value": 0}],
                    suggestion={
                        "action": "manual",
                        "next_command": (
                            "确认无人引用后可起 `kind=update` payload.enabled=false 的归档提案；"
                            "注意：disabled 但短期保留的资产也会出现在此列表，请向运营确认后再动手"
                        ),
                        "cleanup_breaks_asset": False,
                    },
                ))

    # ---- broken_ref：文本中提到的资产代码不在 existing ----
    if show_broken:
        for k, rows in assets_by_kind.items():
            for r in rows:
                code = r.get("code") or r.get("table_name") or "?"
                for f in TEXT_FIELDS.get(k, ()):
                    val = r.get(f)
                    if not isinstance(val, str):
                        continue
                    mentioned = _extract_code_refs(val)
                    missing = mentioned - all_codes_flat
                    if not missing:
                        continue
                    findings.append(make_finding(
                        kind=k,
                        code=code,
                        category="broken_ref",
                        severity="error",
                        evidence=[{
                            "field": f,
                            "missing_codes": sorted(missing),
                        }],
                        suggestion={
                            "action": "cleanup",
                            "next_command": (
                                "改 `" + f + "` 里的死引用——要么替换为实际存在的资产 code、"
                                "要么删除该段；走 `propose new --target-kind " + k + " --target-code " + code + " --kind update`"
                            ),
                            "cleanup_breaks_asset": False,
                        },
                    ))

    # ---- contract 标准引用键：坏引用（仅当被引用的 kind 也在本次审计范围内才判）----
    if show_broken:
        for r in assets_by_kind.get("workflow", []):
            code = r.get("code") or "?"
            for key, codes in _contract_refs(r.get("contract")).items():
                target_kind = CONTRACT_REF_KEYS[key]
                if target_kind not in existing_codes:
                    continue
                missing = [c for c in codes if c not in existing_codes[target_kind]]
                if not missing:
                    continue
                findings.append(make_finding(
                    kind="workflow",
                    code=code,
                    category="broken_ref",
                    severity="error",
                    evidence=[{"field": f"contract.{key}", "missing_codes": missing}],
                    suggestion={
                        "action": "cleanup",
                        "next_command": (
                            f"contract.{key} 里的 code 不存在或已停用——替换为在用资产 code 或移除；"
                            f"走 `propose new --target-kind workflow --target-code {code} --kind update`"
                        ),
                        "cleanup_breaks_asset": False,
                    },
                ))

    # ---- contract 依赖未随工作流入包：按当前版本 manifest 里的 contract 快照判 ----
    for rpv in rpvs:
        if not rpv.get("is_current"):
            continue
        manifest = manifest_cache.get((rpv["role_code"], rpv["version"]), {})
        rp_tag = f"{rpv['role_code']}@{rpv['version']}({rpv['status']})"
        pack_codes = {
            "method": _manifest_codes(manifest, "method"),
            "metric": _manifest_codes(manifest, "metric"),
        }
        for wf in manifest.get("workflows") or []:
            if not isinstance(wf, dict):
                continue
            wf_code = wf.get("id") or wf.get("code") or "?"
            absent = {
                key: [c for c in codes if c not in pack_codes[CONTRACT_REF_KEYS[key]]]
                for key, codes in _contract_refs(wf.get("contract")).items()
            }
            absent = {k: v for k, v in absent.items() if v}
            if not absent:
                continue
            findings.append(make_finding(
                kind="workflow",
                code=wf_code,
                category="contract_ref_not_in_pack",
                severity="warn",
                evidence=[{"role_pack": rp_tag, **{f"contract.{k}": v for k, v in absent.items()}}],
                affected_role_packs=[rp_tag],
                suggestion={
                    "action": "manual",
                    "next_command": (
                        "工作流声明依赖的方法 / 指标没编进这个角色包：下次发 role_pack_version 时把它们加进 "
                        "method_codes / metric_codes，或确认依赖声明本身写错了再改工作流"
                    ),
                    "cleanup_breaks_asset": False,
                },
            ))

    # ---- table_acl 列漂移 ----
    #
    # 列权限是**黑名单**：allowed_columns 里只有 "!列名" 生效（口径见 PRD §7.2.4）。
    # 判据据此分两路——旧实现拿整个 allowed_columns 去减真实列，结果是配得越规范误报
    # 越多（"!id_card" 永远不在真实列名里），而真正危险的漂移反而查不出来。
    #
    # 陈旧禁列定 error 而非 warn：网关会把禁列与真实列取交集，所以这类条目是**真的没在
    # 防护**，配置上却看起来还在防。
    #
    # 这里手写 "!" 前缀解析而不是复用 common/sql_guard.parse_denied_columns，是因为本
    # skill 作为独立包分发，不能 import vangogh。改 "!" 约定时记得同步这里。
    real_columns_cache: dict[str, set[str]] = {}
    for rpv in rpvs:
        if not rpv.get("is_current"):
            continue
        manifest = manifest_cache.get((rpv["role_code"], rpv["version"]), {})
        rp_tag = f"{rpv['role_code']}@{rpv['version']}({rpv['status']})"
        for acl in (manifest.get("table_acl") or []):
            name = acl.get("table_name")
            if not name:
                continue
            cols_cfg = [c for c in (acl.get("allowed_columns") or []) if isinstance(c, str)]

            legacy_allows = {c for c in cols_cfg if c != "*" and not c.startswith("!")}
            if legacy_allows:
                findings.append(make_finding(
                    kind="table_doc",
                    code=name,
                    category="table_acl_legacy_allowlist",
                    severity="warn",
                    evidence=[{
                        "field": "allowed_columns",
                        "role_pack": rp_tag,
                        "legacy_allowlist_entries": sorted(legacy_allows)[:20],
                        "entry_count": len(legacy_allows),
                    }],
                    affected_role_packs=[rp_tag],
                    suggestion={
                        "action": "cleanup",
                        "next_command": (
                            "白名单残留：这些正向列名条目在黑名单语义下不生效（不限制任何权限），"
                            "看起来却像一份经过挑选的可见列清单。下次发 role_pack_version 时改用 "
                            "`denied_columns` 只写真正要禁的列；平台现在也会拒绝新写入的正向条目"
                        ),
                        "cleanup_breaks_asset": False,
                    },
                ))

            denied = {c[1:] for c in cols_cfg if c.startswith("!")}
            if not denied:
                continue
            if name not in real_columns_cache:
                resp = None
                try:
                    resp = request_get(f"/_introspect/duckdb/tables/{name}")
                except Exception:
                    resp = None
                cols = {c.get("name") for c in (resp or {}).get("columns") or []}
                real_columns_cache[name] = cols
            real_cols = real_columns_cache.get(name) or set()
            if not real_cols:
                continue
            stale_denies = denied - real_cols
            if stale_denies:
                findings.append(make_finding(
                    kind="table_doc",
                    code=name,
                    category="table_acl_stale_deny",
                    severity="error",
                    evidence=[{
                        "field": "allowed_columns",
                        "role_pack": rp_tag,
                        "denied_but_absent_in_real_table": sorted(stale_denies),
                    }],
                    affected_role_packs=[rp_tag],
                    suggestion={
                        "action": "manual",
                        "next_command": (
                            "禁列指向的字段在真实表中已不存在——这道保护当前是**失效**的。"
                            "先确认该列是改名还是下线：改名了要把新列名补进 denied_columns"
                            "（否则敏感数据换个名字就暴露了），确实下线了再从配置里删掉"
                        ),
                        "cleanup_breaks_asset": False,
                    },
                ))

    # ---- params_schema 自洽：sql_template / method ----
    # 扫哪个字段、用哪种提取器，都由 PLACEHOLDER_FIELDS 声明（见其定义处的注释：
    # method.script_example 不是模板，用 {name} / :name 去扫它必然整批误报）。
    for k, (text_field, extractors) in PLACEHOLDER_FIELDS.items():
        if k not in assets_by_kind:
            continue  # --kind 可能只扫一类
        for r in assets_by_kind.get(k, []):
            schema = r.get("params_schema")
            text = r.get(text_field) or ""
            if not schema and not text:
                continue
            if k == "method" and not _PARAMS_TOKEN_RE.search(text):
                # 脚本完全不读 params：它不是参数驱动的脚本（多为清单/参考代码），
                # schema 与正文之间无可比之处。也顺带豁免 locals().update(params)
                # 这类非标准读法，避免把老误报换成新误报。
                continue
            schema_keys = set(_schema_specs(schema))
            placeholders: set[str] = set()
            for extract in extractors:
                placeholders |= extract(text)
            schema_only = schema_keys - placeholders
            text_only = placeholders - schema_keys
            if not schema_keys and not placeholders:
                continue
            if schema_only or text_only:
                findings.append(make_finding(
                    kind=k,
                    code=r.get("code") or "?",
                    category="param_unbound",
                    severity="warn",
                    evidence=[{
                        "field": text_field,
                        "in_schema_not_in_text": sorted(schema_only),
                        "in_text_not_in_schema": sorted(text_only),
                    }],
                    suggestion={
                        "action": "cleanup",
                        "next_command": (
                            "params_schema 与正文占位符不一致——补齐缺失项或删除冗余项后走 "
                            "`propose new --target-kind " + k + " --target-code " + (r.get("code") or "?") + " --kind update`"
                        ),
                        "cleanup_breaks_asset": False,
                    },
                ))

    # ---- legacy 模板里平台不替换的占位符：取数静默为空，比 param_unbound 严重 ----
    for r in assets_by_kind.get("sql_template", []):
        unsupported = _sql_legacy_unsupported_vars(r.get("sql") or "")
        if not unsupported:
            continue
        code = r.get("code") or "?"
        findings.append(make_finding(
            kind="sql_template",
            code=code,
            category="placeholder_unsupported",
            severity="error",
            evidence=[{"field": "sql", "unsupported_placeholders": sorted(unsupported)}],
            affected_role_packs=[
                f"{ref.get('role_pack_code', '?')}@{ref.get('version', '?')}({ref.get('status', '?')})"
                for ref in (r.get("references") or [])
            ],
            suggestion={
                "action": "cleanup",
                "next_command": (
                    "模板不含 Jinja 定界符，平台按 legacy 渲染、只替换 `:name`；`{name}` / `%(name)s` "
                    "会原样残留进 SQL（如 dt = '{data_date}'），取数静默为 0 行。改写为 Jinja2 "
                    "`'{{ name }}'`（值位置外层引号由模板提供）后走 `propose new --target-kind "
                    "sql_template --target-code " + code + " --kind update`"
                ),
                "cleanup_breaks_asset": False,
            },
        ))

    # ---- 模板渲染层检查（三条，随 SUPPORTED_TEMPLATE_ENGINES 自动启停）----
    #
    # 这一组刻意不把"平台当期实现"写死成结论。旧版本把"含 Jinja2 = 运行期必失败"硬编码
    # 成 error 级 finding，平台一旦支持 Jinja2，它就从守护栏变成错误信息源——而运营是
    # 照着 next_command 干活的。现在改由 SUPPORTED_TEMPLATE_ENGINES 推导。
    for r in assets_by_kind.get("sql_template", []):
        sql = r.get("sql") or ""
        constructs = _JINJA_CONSTRUCT_RE.findall(sql)
        if not constructs:
            continue  # 纯 :name 老模板：下面三条检查都不适用
        code = r.get("code") or "?"
        affected = [
            f"{ref.get('role_pack_code', '?')}@{ref.get('version', '?')}({ref.get('status', '?')})"
            for ref in (r.get("references") or [])
        ]

        # 检查 1：template_unrenderable —— 引擎还不支持 Jinja2 时，含 Jinja 构造的模板
        # 运行期占位符会原样残留 → SQL 解析失败。引擎支持后本条自动消失，无需改模板。
        if not _JINJA2_SUPPORTED:
            findings.append(make_finding(
                kind="sql_template",
                code=code,
                category="template_unrenderable",
                severity="error",
                evidence=[{
                    "field": "sql",
                    "construct_count": len(constructs),
                    "samples": sorted({c.strip()[:60] for c in constructs})[:5],
                }],
                affected_role_packs=affected,
                suggestion={
                    "action": "manual",
                    "next_command": (
                        "平台渲染器当前声明的能力为 "
                        f"{sorted(SUPPORTED_TEMPLATE_ENGINES)}，不含 jinja2；本模板含 "
                        "`{{ }}`/`{% %}` 构造，运行期占位符会原样残留导致 SQL 执行失败。"
                        "处置：要么等平台引入 Jinja2 渲染（届时本条自动消失，模板无需改动），"
                        "要么把模板改写成 `:name` 形态（注意 `:name` 无法表达 IN(list) 展开"
                        "与动态 GROUP BY，改写会丢掉参数化聚合能力）。"
                    ),
                    "cleanup_breaks_asset": False,
                },
            ))

        # 检查 2：无引号参数。平台必然拒绝的报 template_param_unrenderable（error），
        # 落标识符（列名）位置且缺 enum 的报 template_identifier_param_unsafe（info）。
        specs = _schema_specs(r.get("params_schema"))
        bare, mixed, bad_type = _classify_bare_params(sql, specs)
        if mixed or bad_type:
            findings.append(make_finding(
                kind="sql_template",
                code=code,
                category="template_param_unrenderable",
                severity="error",
                evidence=[{
                    "field": "sql",
                    "numeric_params_quoted_and_bare": sorted(mixed),
                    "non_identifier_type_params": bad_type,
                    "note": (
                        "引号内外混用的数值参数入库即被拒；非标识符类型参数只要传值，"
                        "渲染必然报错（被 {% if %} 包住且不传时才能跑通）"
                    ),
                }],
                affected_role_packs=affected,
                suggestion={
                    "action": "manual",
                    "next_command": (
                        "数值参数统一写成不加引号（如 `INTERVAL {{ n }} MONTH`，平台按数值"
                        "输出并自带分隔），不要同一参数一处加引号一处不加。bool / object "
                        "参数只能用在 `{% if %}` 条件里，数组只能做 `{% for %}` 迭代源，"
                        "不能直接 `{{ }}` 输出。改完 `kind=update`，起提案前用 "
                        "`run_template_sql` 实跑一次。"
                    ),
                    "cleanup_breaks_asset": False,
                },
            ))
        no_enum = sorted(
            n for n in bare if not (specs.get(n) or {}).get("enum")
        )
        if no_enum:
            findings.append(make_finding(
                kind="sql_template",
                code=code,
                category="template_identifier_param_unsafe",
                # info 而非 error：平台的标识符白名单目前由角色包 ACL + 表元数据
                # 派生兜底（见 gateway/query_service._build_render_policy），
                # 所以"缺 enum"不等于漏洞，只是白名单粒度粗。
                severity="info",
                evidence=[{
                    "field": "sql",
                    "identifier_params_without_enum": no_enum,
                    "note": "这些参数的取值会被当列名直接拼进 SQL（无引号包裹）",
                }],
                affected_role_packs=affected,
                suggestion={
                    "action": "manual",
                    "next_command": (
                        "该参数落 SQL 标识符位置，字面量转义在这里无效（包引号会变成常量"
                        "字符串），只能靠白名单。平台当前用角色包可见表的列并集兜底，"
                        "粒度粗——凡可见列皆可 GROUP BY。若要收窄到业务维度集合，"
                        f"给 params_schema 里这些参数补 enum：{no_enum}。"
                    ),
                    "cleanup_breaks_asset": False,
                },
            ))

        # 检查 3：template_syntax_error —— 语法错与引擎是否上线无关（作者意图已经是
        # Jinja2）。jinja2 是 optional import：skill 的自检只装 pyyaml + httpx，
        # 把它变成硬依赖会让所有已安装机器的 doctor 变红。
        if _JINJA_PARSER is not None:
            try:
                _JINJA_PARSER(sql)
            except Exception as exc:  # noqa: BLE001 - 第三方异常类型不稳定，按消息报出
                findings.append(make_finding(
                    kind="sql_template",
                    code=code,
                    category="template_syntax_error",
                    severity="error",
                    evidence=[{
                        "field": "sql",
                        "error": str(exc)[:200],
                        "lineno": getattr(exc, "lineno", None),
                    }],
                    affected_role_packs=affected,
                    suggestion={
                        "action": "manual",
                        "next_command": (
                            "模板 Jinja2 语法有误，任何引擎下都渲染不出来。"
                            "按 evidence.lineno 定位后走 `propose new --target-kind "
                            f"sql_template --target-code {code} --kind update` 修正。"
                        ),
                        "cleanup_breaks_asset": False,
                    },
                ))

    return findings


# ---------------- audit: content ----------------

def audit_content(
    request_get,
    kinds: list[str],
    patterns_path: Path | None = None,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    patterns = load_audit_patterns(patterns_path)
    if not patterns:
        return findings

    # 拉所有引用关系，便于在 cleanup_breaks_asset 时列受影响 role_pack
    rpvs = _role_pack_versions_to_audit(request_get)
    asset_to_role_packs: dict[tuple[str, str], list[str]] = {}
    for rpv in rpvs:
        manifest = _load_manifest(request_get, rpv["role_code"], rpv["version"])
        tag = f"{rpv['role_code']}@{rpv['version']}({rpv['status']})"
        for kind_name in ("metric", "method", "sql_template", "workflow"):
            for c in _manifest_codes(manifest, kind_name):
                asset_to_role_packs.setdefault((kind_name, c), []).append(tag)
        sp = manifest.get("system_prompt_code")
        if sp:
            asset_to_role_packs.setdefault(("system_prompt", sp), []).append(tag)
        for acl in (manifest.get("table_acl") or []):
            if acl.get("table_name"):
                asset_to_role_packs.setdefault(("table_doc", acl["table_name"]), []).append(tag)

    # local_info（第一人称主语）上下文豁免：角色自身 <role>__system_prompt 用第一人称是合法口吻；
    # 引号内的命中多为示例用户话术（如 "我只看自营渠道"），都不该当成需清洗的污染。
    def _local_info_skip(
        field_val: str, kind: str, asset_code: str
    ) -> Callable[[dict[str, Any], int, int], bool]:
        own_system_prompt = kind == "system_prompt" and asset_code.endswith(SYSTEM_PROMPT_SUFFIX)
        spans = _quoted_spans(field_val)

        def skip(pattern: dict[str, Any], start: int, end: int) -> bool:
            if pattern["category"] != "local_info":
                return False
            if own_system_prompt:
                return True
            return any(s <= start and end <= e for s, e in spans)

        return skip

    for k in kinds:
        rows = [_get_asset_detail(request_get, k, r) for r in _list_assets(request_get, k)]
        for r in rows:
            code = r.get("code") or r.get("table_name") or "?"
            required = REQUIRED_FIELDS.get(k, ())
            sanitized_payload: dict[str, Any] = {}
            hits_per_field: dict[str, list[dict[str, Any]]] = {}
            diffs: list[str] = []
            break_field: str | None = None
            categories_seen: set[str] = set()

            # 扫所有"主文本字段"，不只是 required——比如 method.script_example 不在 required，但也要清
            scan_fields = set(TEXT_FIELDS.get(k, ())) | set(required)
            for f in scan_fields:
                val = r.get(f)
                if not isinstance(val, str) or not val:
                    continue
                clean, hits = sanitize_text(val, patterns, skip=_local_info_skip(val, k, code))
                if hits:
                    hits_per_field[f] = hits
                    sanitized_payload[f] = clean
                    diffs.append(_unified_diff(val, clean, f))
                    for h in hits:
                        categories_seen.add(h["category"])
                    if f in required and cleanup_breaks_asset(val, clean):
                        break_field = break_field or f

            if not hits_per_field:
                continue

            severity = "error" if break_field else "warn"
            affected = asset_to_role_packs.get((k, code), [])
            primary_category = next(iter(categories_seen)) if len(categories_seen) == 1 else "mixed"

            suggestion: dict[str, Any] = {
                "action": "cleanup" if not break_field else "archive",
                "sanitized_payload_diff": "\n\n".join(d for d in diffs if d),
                "sanitized_payload": sanitized_payload,
                "cleanup_breaks_asset": bool(break_field),
                "next_command": (
                    "review 后把 sanitized_payload 转 JSON 文件，跑 "
                    "`propose new --target-kind " + k + " --target-code " + code + " --kind update --payload @clean.json --rationale '清洗外链/本地信息'`"
                    if not break_field
                    else (
                        "清洗后必填字段 `" + (break_field or "?") + "` 失效——建议改造为参数化（把外链换成 sql_template.params_schema 占位符，"
                        "由客户端注入），或起 `kind=update` payload.enabled=false 归档；下手前先评估上方 affected_role_packs"
                    )
                ),
            }

            findings.append(make_finding(
                kind=k,
                code=code,
                category=primary_category if primary_category != "mixed" else "external_link",
                severity=severity,
                evidence=[
                    {"field": f, "hits": h} for f, h in hits_per_field.items()
                ],
                affected_role_packs=affected,
                suggestion=suggestion,
                extra={"categories_seen": sorted(categories_seen)},
            ))

    return findings


# ---------------- audit: role governance ----------------
#
# 判断标准全部在 governance_checklist.yaml；这里只提供 detector 实现。detector 签名：
#   (ctx: dict, params: dict) -> list[{"evidence": [...], "severity"?: str}]
# 返回空列表即该条通过；带 severity 的命中会覆盖清单里的缺省级别（如体量超过 error 阈值）。

GOVERNANCE_SEVERITIES = ("error", "warn", "info")
_ROUTABLE_KINDS = ("metric", "method", "sql_template", "workflow")

_WIKI_REF_RE = re.compile(r"\[\[([A-Za-z0-9_\-]+)\]\]")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_INLINE_SQL_RE = re.compile(r"\bSELECT\b[\s\S]{0,400}?\bFROM\b", re.IGNORECASE)
_SQL_FENCE_RE = re.compile(r"```\s*sql\b", re.IGNORECASE)
_LIST_ITEM_RE = re.compile(r"^\s*(?:\d+[.)、]|[-*+])\s+(.*)$")
_TABLE_ROW_RE = re.compile(r"^\s*\|(.+)\|\s*$")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-]+")
# 长文本参数 / 字段值里「指向本地文件」的 @ 写法；@张三 这类提及不算
ATFILE_RE = re.compile(r"^\s*@(?:/|~|\.{1,2}/|[A-Za-z]:\\)")
_OBSERVATION_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("year_month", re.compile(r"(?<![\d.])20\d{2}-(?:0[1-9]|1[0-2])(?:-\d{2})?(?![\d])")),
    ("large_number", re.compile(r"(?<![\w.])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w])|(?<![\w.])\d{5,}(?:\.\d+)?(?![\w.])")),
    ("decimal_percent", re.compile(r"(?<![\w.])-?\d+\.\d+\s?%")),
)


def _snippet(text: str, start: int, end: int, pad: int = 30) -> str:
    return text[max(0, start - pad): end + pad].replace("\n", " ")


def _markdown_sections(text: str) -> list[tuple[int, str, list[str]]]:
    """按 markdown 标题切段：[(级别, 标题文本, 段内行)]；首个标题前的内容记为 (0, "", 行)。

    围栏代码块里的 ``# 注释`` 不当标题。
    """
    sections: list[tuple[int, str, list[str]]] = [(0, "", [])]
    in_fence = False
    for line in text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        m = None if in_fence else _HEADING_RE.match(line)
        if m:
            sections.append((len(m.group(1)), m.group(2).strip(), []))
        else:
            sections[-1][2].append(line)
    return sections


def _section_lines(sections: list[tuple[int, str, list[str]]], i: int) -> list[str]:
    """第 i 段连同其下级子段（更深的标题）的全部行。"""
    level, _, lines = sections[i]
    out = list(lines)
    for sub_level, _, sub_lines in sections[i + 1:]:
        if sub_level <= level:
            break
        out.extend(sub_lines)
    return out


def _code_re(code: str) -> re.Pattern[str]:
    """按 code 完整边界匹配，避免 ``sql_gmv`` 命中 ``sql_gmv_daily``。"""
    return re.compile(rf"(?<![A-Za-z0-9_\-]){re.escape(code)}(?![A-Za-z0-9_\-])")


def _detect_prompt_size(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    n = len(ctx["prompt"])
    warn_at = int(params.get("warn_chars", 5000))
    error_at = int(params.get("error_chars", 10**9))
    if n <= warn_at:
        return []
    hit: dict[str, Any] = {"evidence": [{"field": "content", "chars": n, "warn_chars": warn_at, "error_chars": error_at}]}
    if n > error_at:
        hit["severity"] = "error"
    return [hit]


def _detect_redline_index(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    heading_re = re.compile(params.get("heading_pattern") or "红线")
    max_items = int(params.get("max_items", 8))
    max_chars = int(params.get("max_item_chars", 160))
    hits: list[dict[str, Any]] = []
    sections = _markdown_sections(ctx["prompt"])
    for i, (_, title, _) in enumerate(sections):
        if not title or not heading_re.search(title):
            continue
        # 红线按子标题分组时，条目落在下级段里，一并计入
        lines = _section_lines(sections, i)
        items = [m.group(1) for m in (_LIST_ITEM_RE.match(ln) for ln in lines) if m]
        long_items = [it[:60] for it in items if len(it) > max_chars]
        unlinked = (
            [it[:60] for it in items if not _WIKI_REF_RE.search(it)]
            if params.get("require_ref") else []
        )
        if len(items) > max_items or long_items or unlinked:
            hits.append({"evidence": [{
                "field": "content",
                "section": title,
                "items": len(items),
                "max_items": max_items,
                "too_long": long_items,
                "without_ref": unlinked,
            }]})
    return hits


def _detect_routing_table(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    bound_n = sum(len(ctx["bound"][k]) for k in _ROUTABLE_KINDS)
    if bound_n == 0:
        return []
    keywords = [str(k).lower() for k in params.get("header_keywords") or []]
    need = int(params.get("min_header_hits", 2))
    for line in ctx["prompt"].splitlines():
        m = _TABLE_ROW_RE.match(line)
        if not m:
            continue
        cells = m.group(1).lower()
        if sum(1 for k in keywords if k in cells) >= need:
            return []
    return [{"evidence": [{"field": "content", "bound_assets": bound_n, "routing_table": None}]}]


def _detect_inline_sql(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    text = ctx["prompt"]
    spans = [m.span() for m in _INLINE_SQL_RE.finditer(text)]
    fences = len(_SQL_FENCE_RE.findall(text))
    if not spans and not fences:
        return []
    return [{"evidence": [{
        "field": "content",
        "select_count": len(spans),
        "sql_fences": fences,
        "snippets": [_snippet(text, s, min(e, s + 80), pad=0) for s, e in spans[:5]],
    }]}]


def _detect_inline_table_doc(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    tables = ctx["tables"]
    if not tables:
        return []
    headings = [title for _, title, _ in _markdown_sections(ctx["prompt"]) if title]
    hit = sorted(t for t in set(tables) if any(_code_re(t).search(h) for h in headings))
    if not hit:
        return []
    return [{"evidence": [{"field": "content", "tables_as_headings": hit}]}]


def _detect_hardcoded_observation(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    # 行内代码（`WHERE dt = '20260101'` 这类语法示例）不算观测；围栏代码块里的字面量照报，
    # 那正是会随数据积累过时的示例 SQL。
    text = _INLINE_CODE_RE.sub(lambda m: " " * len(m.group(0)), ctx["prompt"])
    limit = int(params.get("max_snippets", 8))
    counts: dict[str, int] = {}
    snippets: list[str] = []
    for name, rx in _OBSERVATION_RES:
        for m in rx.finditer(text):
            counts[name] = counts.get(name, 0) + 1
            if len(snippets) < limit:
                snippets.append(_snippet(text, *m.span()))
    if not counts:
        return []
    return [{"evidence": [{"field": "content", "counts": counts, "snippets": snippets}]}]


def _prompt_refs(text: str) -> set[str]:
    """提示词里的资产引用：``[[code]]`` + 约定前缀 code（与 broken_ref 共用同一套抽取口径）。

    系统提示词 code 不算：它不经 manifest 绑定，提到它（如「遵守 sp_xxx 的全局约束」）不是路由。
    """
    refs = set(_WIKI_REF_RE.findall(text)) | _extract_code_refs(text)
    return {r for r in refs if not is_system_prompt_code(r)}


def _detect_ref_not_in_pack(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    bound = set().union(*(ctx["bound"][k] for k in _ROUTABLE_KINDS))
    tables = set(ctx["tables"])
    missing = sorted(r for r in ctx["prompt_refs"] if r not in bound and r not in tables)
    if not missing:
        return []
    return [{"evidence": [{"field": "content", "refs_not_bound": missing}]}]


def _detect_bound_asset_unrouted(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    texts = ctx["asset_texts"]
    # code 只由 [A-Za-z0-9_-] 组成，按这个字符集切词计数即等价于按完整边界匹配
    corpus = Counter(tok for text in texts.values() for tok in _TOKEN_RE.findall(text))
    unrouted: dict[str, list[str]] = {}
    for kind in _ROUTABLE_KINDS:
        for code in sorted(ctx["bound"][kind]):
            if code in ctx["prompt_refs"]:
                continue
            # 全文命中数多于自身文本里的命中数 = 有其他资产引用了它
            if corpus[code] > _TOKEN_RE.findall(texts.get(code, "")).count(code):
                continue
            unrouted.setdefault(kind, []).append(code)
    if not unrouted:
        return []
    return [{"evidence": [{"field": "manifest", "unrouted": unrouted}]}]


def _looks_like_atfile(value: Any) -> bool:
    """整段值就是一个 @路径（展开失败、被当字面量写进去的典型形态）。"""
    return isinstance(value, str) and bool(ATFILE_RE.match(value)) and len(value.strip().split()) == 1


def _detect_atfile_literal(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    history = [v["version"] for v in ctx["versions"] if _looks_like_atfile(v.get("change_summary"))]
    current = ctx["version"]
    if current in history:
        evidence.append({"field": "change_summary", "version": current})
    for code, text in ctx["asset_texts"].items():
        if _looks_like_atfile(text):
            evidence.append({"field": "asset_text", "code": code})
    if _looks_like_atfile(ctx["prompt"]):
        evidence.append({"field": "content", "code": ctx["prompt_code"]})
    if not evidence:
        return []
    evidence.append({"field": "history", "versions_with_literal": history})
    return [{"evidence": evidence}]


def _detect_stale_ref(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    current = next((v for v in ctx["versions"] if v.get("version") == ctx["version"]), {})
    refs = current.get("stale_refs") or []
    if not refs and not current.get("stale_ref_count"):
        return []
    return [{"evidence": [{"field": "stale_refs", "version": ctx["version"], "refs": refs}]}]


_FETCH_FAILED = object()     # 无权限 / 不可达：无法核实
_FETCH_NOT_FOUND = object()  # 404：对象确实不存在


def _fetched(value: Any) -> bool:
    return value is not _FETCH_FAILED and value is not _FETCH_NOT_FOUND


def memo_get(request_get, cache: dict[str, Any]):
    """按 path 缓存的只读 GET（失败也缓存、再次访问照原样抛出）；--all 下多个角色共用一份 cache。"""
    def get(path: str) -> Any:
        if path not in cache:
            try:
                cache[path] = request_get(path)
            except RequestFailedError as exc:
                cache[path] = exc
        hit = cache[path]
        if isinstance(hit, RequestFailedError):
            raise hit
        return hit
    return get


def _fetch(ctx: dict[str, Any], path: str) -> Any:
    """存在性核对用的探查：失败不中断体检，404 返回 ``_FETCH_NOT_FOUND``、其余返回 ``_FETCH_FAILED``。"""
    try:
        return ctx["get"](path)
    except RequestFailedError as exc:
        return _FETCH_NOT_FOUND if exc.status_code == 404 else _FETCH_FAILED


def _check_assets_exist(ctx, tables_meta, missing, disabled, unverified) -> None:
    """绑定的 + 提示词引用的资产，都必须在后台存在且启用。"""
    live: dict[str, tuple[str, bool]] = {}
    for kind in _ROUTABLE_KINDS:
        # 默认列表只返回在用资产；已停用的要带 archived=true 另拉，否则停用会被误报成不存在
        for path in (ASSET_PATHS[kind], f"{ASSET_PATHS[kind]}?archived=true"):
            rows = _fetch(ctx, path)
            if not _fetched(rows):
                unverified.append({"check": f"{kind} 列表", "path": path})
                return
            live.update({r["code"]: (kind, r.get("enabled", True)) for r in rows or [] if r.get("code")})
    wanted: dict[str, str] = {c: k for k in _ROUTABLE_KINDS for c in ctx["bound"][k]}
    for ref in ctx["prompt_refs"]:
        if ref not in wanted and ref not in ctx["tables"] and ref not in tables_meta:
            wanted[ref] = "prompt_ref"
    for code, origin in sorted(wanted.items()):
        if code not in live:
            missing.setdefault(origin, []).append(code)
        elif not live[code][1]:
            disabled.setdefault(live[code][0], []).append(code)


def _check_table_exists(ctx, table, meta, missing, disabled, unverified) -> None:
    """一张授权表须已登记表元数据，且在其数据源（业务库 / 远程源）里真实存在。"""
    if meta is None:
        missing.setdefault("table_meta", []).append(table)
        return
    source = meta.get("source_code")
    if not source:
        _check_business_table(ctx, table, missing, unverified)
        return
    resp = _fetch(ctx, "/_introspect/sources")
    if not _fetched(resp):
        unverified.append({"check": "远程数据源列表", "table": table})
        return
    src = next((x for x in (resp or {}).get("sources", []) if x.get("code") == source), None)
    if src is None:
        missing.setdefault("data_source", []).append(f"{source}（{table}）")
    elif not src.get("enabled", True):
        disabled.setdefault("data_source", []).append(f"{source}（{table}）")
    else:
        remote = _remote_table_names(ctx, source)
        if remote is None:
            unverified.append({"check": "远端可查表", "source": source, "table": table})
        elif table not in remote:
            missing.setdefault("remote_table", []).append(f"{source}.{table}")


def _check_business_table(ctx, table, missing, unverified) -> None:
    """本地业务库表：先比表清单（只含 BASE TABLE），不在清单里再单表探查一次——视图只在后者可见。"""
    rows = _fetch(ctx, "/_introspect/duckdb/tables")
    if not _fetched(rows):
        unverified.append({"check": "业务库表清单", "table": table})
        return
    if not rows:
        # allowed_schemas 未配置时清单恒为空，单表探查也会全 404，判不了
        unverified.append({"check": "业务库表清单为空（allowed_schemas 未配置？）", "table": table})
        return
    if table in {r.get("name") for r in rows}:
        return
    probe = _fetch(ctx, f"/_introspect/duckdb/tables/{table}")
    if probe is _FETCH_NOT_FOUND:
        missing.setdefault("business_db_table", []).append(table)
    elif probe is _FETCH_FAILED:
        unverified.append({"check": "业务库单表探查", "table": table})


def _remote_table_names(ctx, source: str) -> set[str] | None:
    """远端可查表名集合；取不到返回 None。

    优先用 health（远端 /me 一次调用带回可查表清单）；/me 没给表清单时才退回结构对比接口
    ——后者会对每张已同步表逐个拉远端结构，代价高。
    """
    health = _fetch(ctx, f"/_introspect/sources/{source}/health")
    tables = (health.get("me") or {}).get("tables") if isinstance(health, dict) else None
    if isinstance(tables, list):
        return {t if isinstance(t, str) else (t or {}).get("name") for t in tables}
    diff = _fetch(ctx, f"/_introspect/sources/{source}/tables")
    if not isinstance(diff, dict):
        return None
    return {t.get("name") for t in diff.get("tables") or []}


def _detect_ref_existence(ctx: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    missing: dict[str, list[str]] = {}
    disabled: dict[str, list[str]] = {}
    unverified: list[dict[str, Any]] = []
    table_rows = _fetch(ctx, "/tables")
    tables_ok = _fetched(table_rows)
    if not tables_ok:
        unverified.append({"check": "表元数据列表", "path": "/tables"})
    tables_meta = {(r.get("name") or r.get("table_name")): r for r in table_rows or []} if tables_ok else {}
    _check_assets_exist(ctx, tables_meta, missing, disabled, unverified)
    if tables_ok:
        for table in ctx["tables"]:
            _check_table_exists(ctx, table, tables_meta.get(table), missing, disabled, unverified)

    hits: list[dict[str, Any]] = []
    if missing:
        hits.append({"severity": "error", "evidence": [{"field": "existence", "missing": missing}]})
    if disabled or unverified:
        hits.append({"severity": "warn", "evidence": [{
            "field": "existence",
            "disabled": disabled,
            "unverified": unverified,
        }]})
    return hits


# ---- 资产健康：全平台审计（重复 / 引用健全 / 内容卫生）按角色归属切片 ----
# 三项审计本身是全平台扫描，结果按 params 缓存在 ctx["cache"]，--all 下只跑一次；
# 归属到某角色的发现进该角色的体检，谁都不归属的（孤儿等）由 audit_platform_unowned 报出。

PLATFORM_AUDITS: dict[str, Callable[[Any, dict[str, Any]], list[dict[str, Any]]]] = {
    "asset_duplicates": lambda get, p: audit_duplicates(
        get, list(ASSET_KINDS),
        similarity=float(p.get("similarity", 0.75)),
        allowlist_path=path_from_arg(p.get("allowlist"), _SCRIPTS_DIR),
    ),
    # 当前版本的 stale_ref 由 stale_ref detector 判，这里不重复扫
    "reference_health": lambda get, p: audit_references(
        get, list(ASSET_KINDS), show_orphaned=True, show_broken=True, show_stale=False,
    ),
    "content_hygiene": lambda get, p: audit_content(
        get, list(ASSET_KINDS), patterns_path=path_from_arg(p.get("patterns"), _SCRIPTS_DIR),
    ),
}
_PLATFORM_UNVERIFIED = {"field": "audit", "unverified": "全平台扫描失败（令牌缺权限或后台不可达），本项无法核实"}


def _platform_findings(ctx: dict[str, Any], item: dict[str, Any]) -> list[dict[str, Any]] | None:
    """条目对应的全平台审计结果（已按 exclude_categories 过滤、category 前缀条目 id、suggestion 并入清单字段）；
    扫描失败返回 None。"""
    params = dict(item["params"])
    exclude = set(params.pop("exclude_categories", None) or [])
    key = f"__platform_audit__:{item['detector']}:{json.dumps(params, sort_keys=True, default=str)}"
    cache = ctx["cache"]
    if key not in cache:
        try:
            cache[key] = PLATFORM_AUDITS[item["detector"]](ctx["get"], params)
        except RequestFailedError:
            cache[key] = None
    if cache[key] is None:
        return None
    checklist_fields = _checklist_fields(item)
    return [
        {**f, "category": f"{item['id']}_{f['category']}", "suggestion": {**f["suggestion"], **checklist_fields}}
        for f in cache[key]
        if f["category"] not in exclude
    ]


def role_scope(ctx: dict[str, Any]) -> set[str]:
    """角色拥有的资产：已绑定资产 + 授权表 + 本角色提示词。"""
    return set().union(*ctx["bound"].values()) | set(ctx["tables"]) | {ctx["prompt_code"]}


def _owned_by(finding: dict[str, Any], role_codes: set[str], scope: set[str]) -> bool:
    """发现涉及的资产落在 scope 内，或 affected_role_packs 点名了其中某个角色。"""
    if set(_finding_members(finding)) & scope:
        return True
    return any(str(tag).split("@", 1)[0] in role_codes for tag in finding.get("affected_role_packs") or [])


GOVERNANCE_DETECTORS: dict[str, Callable[[dict[str, Any], dict[str, Any]], list[dict[str, Any]]]] = {
    "ref_existence": _detect_ref_existence,
    "prompt_size": _detect_prompt_size,
    "redline_index": _detect_redline_index,
    "routing_table": _detect_routing_table,
    "inline_sql": _detect_inline_sql,
    "inline_table_doc": _detect_inline_table_doc,
    "hardcoded_observation": _detect_hardcoded_observation,
    "ref_not_in_pack": _detect_ref_not_in_pack,
    "bound_asset_unrouted": _detect_bound_asset_unrouted,
    "atfile_literal": _detect_atfile_literal,
    "stale_ref": _detect_stale_ref,
}


def load_governance_checklist(path: Path | None) -> list[dict[str, Any]]:
    """读治理清单；缺省落到 scripts/governance_checklist.yaml。

    与 audit_patterns / 白名单的「写错静默跳过」不同，这里写错一律 raise：清单就是治理
    标准本身，一条标准因拼错 detector 名而静默失效，体检结果会给出虚假的「已达标」。
    返回仅含 enabled 条目，每条补齐 ``mode``（auto|manual）与 ``detector`` / ``hint``。
    """
    if path is None:
        path = _SCRIPTS_DIR / "governance_checklist.yaml"
    if not path.exists():
        raise ValueError(f"治理清单不存在：{path}")
    raw = yaml.safe_load(path.read_text("utf-8")) or {}
    items = raw.get("items") if isinstance(raw, dict) else None
    if not items or not isinstance(items, list):
        raise ValueError("治理清单为空或缺少顶层 items")
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items, 1):
        # 不走 _load_yaml_section：那里非 dict 条目静默跳过，在这里会让一条标准悄悄消失
        if not isinstance(item, dict):
            raise ValueError(f"治理清单第 {idx} 条不是映射（写成了 {item!r}）")
        item_id = item.get("id")
        missing = [f for f in ("id", "title", "why", "check", "severity", "remedy") if not item.get(f)]
        if missing:
            raise ValueError(f"治理清单条目 {item_id or '?'} 缺字段：{missing}")
        if item_id in seen:
            raise ValueError(f"治理清单条目 id 重复：{item_id}")
        seen.add(item_id)
        if item["severity"] not in GOVERNANCE_SEVERITIES:
            raise ValueError(f"治理清单条目 {item_id} severity 非法：{item['severity']}")
        check = item["check"]
        if not isinstance(check, dict) or len(check) != 1 or next(iter(check)) not in ("auto", "manual"):
            raise ValueError(f"治理清单条目 {item_id} 的 check 须为 {{auto: <detector>}} 或 {{manual: <核对要点>}}")
        if not isinstance(item.get("params", {}) or {}, dict):
            raise ValueError(f"治理清单条目 {item_id} 的 params 须为映射")
        if not isinstance(item.get("exemptions", []) or [], list):
            raise ValueError(f"治理清单条目 {item_id} 的 exemptions 须为列表")
        if not item.get("enabled", True):
            continue
        entry = dict(item)
        if "auto" in check:
            if check["auto"] not in GOVERNANCE_DETECTORS and check["auto"] not in PLATFORM_AUDITS:
                raise ValueError(
                    f"治理清单条目 {item_id} 引用了未注册的 detector：{check['auto']}；"
                    f"可用：{sorted([*GOVERNANCE_DETECTORS, *PLATFORM_AUDITS])}"
                )
            entry["mode"], entry["detector"] = "auto", check["auto"]
        else:
            entry["mode"], entry["hint"] = "manual", check["manual"]
        entry["params"] = item.get("params") or {}
        entry["exemptions"] = item.get("exemptions") or []
        out.append(entry)
    return out


def _bound_asset_texts(get, manifest: dict[str, Any], bound: dict[str, set[str]]) -> dict[str, str]:
    """已绑定 method / sql_template / workflow 的全文，按 code 索引。

    manifest 只内嵌部分资产（如 methods 只收带脚本示例的方法卡），缺的按后台现值补拉，
    否则只被纯文字方法卡引用的资产会被误报「未路由」。
    metric 只有 code 列表与渲染后的 metrics_md（含全部指标自身），拿来判「被引用」会让
    每个指标都自证引用，故不纳入。
    """
    texts: dict[str, str] = {}
    for kind in ("method", "sql_template", "workflow"):
        for ident, item in _manifest_items(manifest, kind):
            texts[ident] = json.dumps(item, ensure_ascii=False, default=str)
        absent = bound[kind] - texts.keys()
        if not absent:
            continue
        for row in _list_assets(get, kind):
            if row.get("code") in absent:
                detail = _get_asset_detail(get, kind, row)
                texts[row["code"]] = json.dumps(detail, ensure_ascii=False, default=str)
    return texts


def _live_prompt(request_get, prompt_code: str) -> str | None:
    """取后台现值的角色提示词（不含 compose 期注入的平台全局前缀）；找不到返回 None。"""
    for row in _list_assets(request_get, "system_prompt"):
        if row.get("code") == prompt_code:
            return (_get_asset_detail(request_get, "system_prompt", row) or {}).get("content")
    return None


def build_governance_context(
    request_get, role_code: str, cache: dict[str, Any] | None = None
) -> dict[str, Any]:
    """拉齐体检所需数据：当前版本 manifest、提示词现值、绑定资产、表 ACL、版本列表。

    所有 GET 经 ``cache`` 记忆化（``--all`` 跨角色共用）；detector 额外探查走 ``_fetch``。
    """
    cache = cache if cache is not None else {}
    get = memo_get(request_get, cache)
    detail = get(f"/role-packs/{role_code}") or {}
    versions = detail.get("versions") or []
    version = detail.get("current_version") or (versions[0].get("version") if versions else None)
    if not version:
        raise ValueError(f"角色包 {role_code} 没有任何版本，无可体检的 manifest")
    manifest = _load_manifest(get, role_code, version)
    bound = {k: _manifest_codes(manifest, k) for k in _ROUTABLE_KINDS}
    prompt_code = manifest.get("system_prompt_code") or f"{role_code}{SYSTEM_PROMPT_SUFFIX}"
    live = _live_prompt(get, prompt_code)
    snapshot = manifest.get("system_prompt")
    if isinstance(snapshot, dict):
        snapshot = snapshot.get("content")
    # 治理对象是后台现值；现值取不到才退回 manifest 快照（快照含平台全局前缀，体量偏大）
    prompt = live if live is not None else (snapshot or "")
    return {
        "get": get,
        "cache": cache,
        "role_code": role_code,
        "version": version,
        "versions": versions,
        "prompt_code": prompt_code,
        "prompt": prompt,
        "prompt_refs": _prompt_refs(prompt),
        "prompt_source": "live" if live is not None else "manifest_snapshot",
        "bound": bound,
        "asset_texts": _bound_asset_texts(get, manifest, bound),
        "tables": [
            t.get("table_name")
            for t in manifest.get("table_acl") or []
            if isinstance(t, dict) and t.get("table_name")
        ],
    }


def governance_metrics(ctx: dict[str, Any]) -> dict[str, Any]:
    return {
        "role_code": ctx["role_code"],
        "version": ctx["version"],
        "prompt_source": ctx["prompt_source"],
        "prompt_chars": len(ctx["prompt"]),
        "prompt_refs": len(ctx["prompt_refs"]),
        "bound": {k: len(v) for k, v in ctx["bound"].items()},
        "tables": len(ctx["tables"]),
    }


_MANUAL_FIELDS = ("id", "group", "title", "why", "hint", "severity", "remedy", "exemptions")


def _checklist_fields(item: dict[str, Any]) -> dict[str, Any]:
    """auto 条目并进 finding.suggestion 的清单字段：处置看 remedy，判断依据看 why。"""
    return {
        "checklist_item": item["id"],
        "title": item["title"],
        "why": item["why"],
        "remedy": item["remedy"],
        "exemptions": item["exemptions"],
    }


def audit_role_governance(
    request_get,
    role_code: str,
    *,
    checklist: list[dict[str, Any]] | None = None,
    cache: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按治理清单体检单个角色包。返回 {metrics, findings, manual_checklist, scope}。只读。

    ``cache`` 供批量体检时跨角色复用只读探查结果（资产列表、全平台审计）。
    资产健康类条目直接产出原审计 finding：保留其 kind/code/severity/suggestion
    （含 sanitized_payload 等可直接起提案的材料），category 前缀条目 id。
    ``checklist`` 缺省读随包的治理清单。
    """
    items = checklist if checklist is not None else load_governance_checklist(None)
    ctx = build_governance_context(request_get, role_code, cache)
    affected = [f"{role_code}@{ctx['version']}"]
    scope = role_scope(ctx)
    findings: list[dict[str, Any]] = []
    manual: list[dict[str, Any]] = []
    for item in items:
        if item["mode"] == "manual":
            manual.append({k: item.get(k) for k in _MANUAL_FIELDS})
            continue
        checklist_fields = _checklist_fields(item)
        if item["detector"] in PLATFORM_AUDITS:
            platform = _platform_findings(ctx, item)
            if platform is not None:
                findings.extend(f for f in platform if _owned_by(f, {role_code}, scope))
                continue
            hits = [{"severity": "warn", "evidence": [_PLATFORM_UNVERIFIED]}]
        else:
            hits = GOVERNANCE_DETECTORS[item["detector"]](ctx, item["params"])
        for hit in hits:
            findings.append(make_finding(
                kind="role_pack",
                code=role_code,
                category=f"{item['id']}_{item['detector']}",
                severity=hit.get("severity") or item["severity"],
                evidence=hit["evidence"],
                affected_role_packs=affected,
                suggestion={"action": "manual", **checklist_fields},
            ))
    return {
        "metrics": governance_metrics(ctx),
        "findings": findings,
        "manual_checklist": manual,
        "scope": sorted(scope),
    }


def audit_platform_unowned(
    request_get,
    checklist: list[dict[str, Any]],
    cache: dict[str, Any],
    owned: set[str],
    role_codes: Iterable[str],
) -> list[dict[str, Any]]:
    """资产健康类条目里不归属任何角色的发现（孤儿、未绑定资产之间的重复等），供 ``--all`` 报出。

    与逐角色体检共用 ``cache``，不重复扫描。
    """
    ctx = {"get": memo_get(request_get, cache), "cache": cache}
    roles = set(role_codes)
    out: list[dict[str, Any]] = []
    for item in checklist:
        if item["mode"] != "auto" or item["detector"] not in PLATFORM_AUDITS:
            continue
        platform = _platform_findings(ctx, item)
        if platform is None:
            out.append(make_finding(
                kind="platform",
                code=item["detector"],
                category=f"{item['id']}_{item['detector']}",
                severity="warn",
                evidence=[_PLATFORM_UNVERIFIED],
                suggestion={"action": "manual", **_checklist_fields(item)},
            ))
            continue
        out.extend(f for f in platform if not _owned_by(f, roles, owned))
    return out


# ---------------- summary helper ----------------

def summarize_findings(findings: Iterable[dict[str, Any]]) -> dict[str, Any]:
    by_cat: dict[str, int] = {}
    by_sev: dict[str, int] = {}
    for f in findings:
        by_cat[f["category"]] = by_cat.get(f["category"], 0) + 1
        by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
    return {"total": sum(by_cat.values()), "by_category": by_cat, "by_severity": by_sev}
