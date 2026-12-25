"""sql_template 渲染安全内核：Jinja2 沙箱 + 参数绑定 + 静态安全检查。

## 为什么需要这一层

平台的 sql_template 是**存在 DB 里、由运营通过 ChangeProposal 编辑的内容资产**，
而参数值来自完全不可信的输入（MCP 链路 = LLM 自由生成；/api/v1 链路 = 第三方系统）。
渲染器的首要任务是让不可信的 params **无法改变模板作者写下的 SQL 结构**。

这件事不能指望下游的 ``sql_guard.validate_sql`` 兜底。那道闸门只做"绝对 ACL 合规"
检查，不与模板原始结构比对——渲染后只要仍是 SELECT、只碰白名单表，就一律放行。
实测三条提权载荷全部穿过闸门（见 tests/unit/test_sql_guard.py 里
test_*_injection_bypasses_column_acl 三例），根因是 sql_guard 在"多表 JOIN 且列无
前缀"时会主动跳过列 ACL。所以标识符白名单不是加固，是本模块存在的前提。

## 两类位置，两套防护（这是整个模块的枢纽）

* **值位置** ``= '{{ x }}'``：靠字面量转义。``finalize`` 钩子把 ``'`` 变 ``''``，
  注入载荷被永久关在字面量内部。
* **标识符位置** ``GROUP BY {{ c }}``：**转义在这里完全无效**——给列名包引号就变成
  常量字符串，不包就是注入点。只能靠白名单（字符集正则 + 成员集合 + 禁列扣除）。
* **裸数值位置** ``INTERVAL {{ n }} MONTH``：声明为 integer/number 的参数落在无引号
  位置时按数值输出。安全性不靠转义，靠两件事：类型校验保证值只能是有限数（渲染结果
  只含数字、``-``、``.``、``e``、``+``），输出**自带分隔**——前后补空格、负数加括号
  （``x -{{ n }}`` 遇 n=-5 渲染成 ``x - (-5) ``，而不是把后半行变成注释的 ``x --5``；
  ``col{{ n }}`` 也不会悄悄拼成另一个列名）。粘连与否要到渲染期才确定（块边界、空白
  控制、注释都会改变紧邻文本），所以不做静态的邻接检查。曾经这类参数一律当列名，
  整数值必报"标识符必须是字符串"，模板必然执行失败。

位置由模板 AST 推断（见 ``_classify_output_positions``），不由参数声明决定。理由：
现网模板的 params_schema 里没有任何 ``identifier`` 声明，若要求先声明才能渲染，
这个修复就修不动任何东西。声明存在时用作交叉校验（写反了报错），不存在时以 AST 为准。

## 三个 Jinja 钩子各自挡什么（每条都有实测依据，勿凭直觉改动）

* ``finalize``：对**每个** ``{{ }}`` 输出生效（含 ``{% for %}`` 循环变量、含编译期
  常量），是无旁路的收口点。**但它不作用于模板原文**（TemplateData 节点不过
  finalize）——所以 finalize 只能产出字面量"内部"文本，**绝不能自己加引号**：
  模板里已有的 ``'{{ p }}'`` 会被双重包裹成 ``''val''``，在 DuckDB 里是
  "空串+裸标识符+空串" → 解析失败。
* ``StrictUndefined``：默认 ``Undefined`` 是静默错值机器——``{% if sku_filter %}``
  缺参数会静默走 else 分支（少一个 WHERE 条件，数放大且无人知道），``{{ x }}``
  缺参数渲染成空串（``>= ''``）。这两种都比报错坏得多。
* ``SandboxedEnvironment``：只挡 dunder 与不安全属性访问，``{{ x.upper() }}`` 与
  ``{{ x | upper }}`` 照样能跑；``env.globals`` 默认还带着 ``range``。所以必须
  ``globals.clear()`` 并用节点白名单（R1/R2）把表达式形状锁死。

## 节点白名单 vs 黑名单

这里刻意用**白名单**，与 ``sql_guard`` 刻意用黑名单相反。理由：SQL 的合法形状会
持续长出新节点（黑名单才不会误伤业务），而模板 DSL 的表达力是我们自己划定的、
应当极小且稳定。现网模板的节点类型全集只有 7 种。模板正文是半可信输入，新增一种
构造理应过一次代码评审。
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from jinja2 import StrictUndefined, Template, nodes
from jinja2.exceptions import SecurityError, TemplateSyntaxError, UndefinedError
from jinja2.sandbox import SandboxedEnvironment

from vangogh.common.errors import (
    TemplateEngineDisabled,
    TemplateIdentifierWhitelistUnavailable,
    TemplateParamInvalid,
    TemplateRenderFailed,
    TemplateSchemaRequired,
    TemplateUnsafe,
)

# ---------------------------------------------------------------------------
# 参数类型表
# ---------------------------------------------------------------------------

# 与客户端 plugins/_shared/vangogh_run_method.py 的 _TYPE_MAP 保持一致。
# 那份是下发到用户机器独立运行的脚本（无 vangogh 包可 import），交付形态强制了
# 这份重复；一致性由 tests/unit/test_param_validation_parity.py 守住。
# bool 必须排在 int 之前判断：Python 里 True 是 int 的实例，反序会让 bool 值悄悄
# 通过 int 校验。
TYPE_MAP: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "str": (str,),
    "int": (int,),
    "integer": (int,),
    "number": (int, float),
    "float": (int, float),
    "bool": (bool,),
    "boolean": (bool,),
    "list": (list,),
    "array": (list,),
    "dict": (dict,),
    "object": (dict,),
}

_IDENT_RE = re.compile(r"^[A-Za-z_一-鿿][\w一-鿿]{0,63}$")

# 可在裸位置按数值输出的参数类型：从 TYPE_MAP 派生，新增数值别名时自动跟上
_NUMERIC_TYPES: frozenset[str] = frozenset(
    k for k, v in TYPE_MAP.items() if set(v) <= {int, float}
)


# Jinja 定界符。用于 legacy / jinja 模式互斥判定。
_JINJA_DELIM_RE = re.compile(r"\{\{|\{%|\{#")

# legacy 模式的 :name 替换。后顾排除 ":" 以免吃掉 DuckDB 的 ::CAST；
# 单次扫描回调替换，避免旧实现"逐参数 str.replace"导致的前缀碰撞
# （params 里有 dt 时会把 :dt_range 改成 <dt值>_range）。
_COLON_PARAM_RE = re.compile(r"(?<!:):([A-Za-z_]\w*)")


class _Omitted:
    """可选参数未提供时的占位。

    ``{% if dt %}`` 要能正常判假（所以 ``__bool__`` 返回 False），但一旦落到
    ``{{ dt }}`` 输出位置就必须报错而不是渲染成空串——那会生成 ``dt = ''`` 这种
    静默错值。原生 ``Undefined`` 做不到前者，``StrictUndefined`` 做不到后者。
    """

    __slots__ = ()

    def __bool__(self) -> bool:
        return False

    def __iter__(self) -> Any:
        return iter(())

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return "<omitted>"


OMITTED = _Omitted()


@dataclass(frozen=True)
class RenderPolicy:
    """一次渲染的安全策略。

    ``allowed_identifiers`` 是"该角色可见表的列名并集，减去被 ACL 显式禁掉的列"；
    ``denied_identifiers`` 单独保留，因为参数自带 ``enum`` 时要走 enum 而不是列宇宙，
    但禁列**从两边都要扣**——这是唯一不商量的一条。
    """

    allowed_identifiers: frozenset[str] = frozenset()
    denied_identifiers: frozenset[str] = frozenset()
    max_array_items: int = 200
    max_rendered_chars: int = 200000
    strict_unknown_params: bool = True
    jinja_enabled: bool = True


@dataclass(frozen=True)
class TemplatePlan:
    """``lint_template`` 的产物：模板的静态分析结论。

    ``lint_template`` 顺带把位置分类算出来了，渲染期直接复用，避免同一份 AST 分析
    跑两遍（也避免两处实现漂移出不一致的判定）。

    **frozen 且被跨请求缓存**（见 ``analyze``）——不要就地修改任何字段，
    ``loop_sources`` / ``declared`` 这两个 dict 也不要。
    """

    mode: str  # "legacy" | "jinja"
    identifier_params: frozenset[str] = frozenset()
    value_params: frozenset[str] = frozenset()
    # 无引号位置的数值参数（也在 value_params 里）：渲染期包成 _BareInt / _BareFloat
    bare_numeric_params: frozenset[str] = frozenset()
    # {% for %} 的迭代源参数名 -> 是否被同名 {% if %} 包裹
    loop_sources: dict[str, bool] = field(default_factory=dict)
    declared: dict[str, dict[str, Any]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 值转义
# ---------------------------------------------------------------------------


def _escape_quotes(text: str, name: str = "<value>", template_code: str = "") -> str:
    """SQL 字面量内部的转义规则——本模块唯一的转义真相源。

    渲染结果可能发往两种方言的执行端，二者对反斜杠的语义**相反**：

    * 本地业务库（MySQL，默认 sql_mode）：``'...'`` 里反斜杠是转义符，
      ``\\' OR 1=1 -- `` 只加倍单引号会渲染成 ``'\\'' OR 1=1 -- '``，引号被提前闭合；
    * DuckDB 方言的远程源：反斜杠是普通字符，若按 MySQL 规则把它加倍，值就被改写了。

    渲染层不知道模板最终落在哪个源上，所以**拒绝含反斜杠的字符串参数**——业务参数
    （渠道名、日期、编码）里没有反斜杠的正当用途。剩下的单引号加倍在两种方言下都是
    完备的闭合防护。``E'...'`` / ``U&'...'`` / ``_utf8mb4'...'`` / ``X'...'`` 等前缀
    由 ``lint_template`` 的 R5 在模板层面禁掉。
    """
    if "\\" in text:
        raise TemplateParamInvalid(
            name,
            "字符串参数不能包含反斜杠（\\）",
            template_code=template_code or None,
        )
    return text.replace("'", "''")


class _BareInt(int):
    """落在无引号位置的整数参数。子类化而不是包一层：``{% if n > 3 %}`` 照常比较，
    只有 finalize 据类型给它补分隔（见 ``sql_literal_body``）。"""

    __slots__ = ()


class _BareFloat(float):
    __slots__ = ()


def _numeric_literal(v: int | float, name: str = "<value>", template_code: str = "") -> str:
    """数值转 SQL 文本的唯一出口。``nan`` / ``inf`` 经 ``str()`` 是裸单词，落在无引号
    位置会被当成列名，所以在这里统一拒绝（Jinja finalize 与 legacy 替换都走这里）。"""
    if isinstance(v, float) and not math.isfinite(v):
        raise TemplateParamInvalid(
            name, f"数值参数必须是有限数，实际 {v!r}", template_code=template_code or None
        )
    return str(v)


def sql_literal_body(v: Any) -> str:
    """产出 SQL 字面量的**内部**文本——不含外层引号。

    外层引号由模板提供（``'{{ p }}'``）。这不是风格选择：finalize 不作用于模板原文，
    若这里返回带引号的完整字面量，模板已有的引号会造成双重包裹。

    转义规则见 :func:`_escape_quotes`（拒绝反斜杠 + 单引号加倍）。
    换行、``--``、``/*``、``#`` 落在字面量内部均惰性无害。
    """
    if isinstance(v, bool):
        # 先于 int 判断：bool 落到值位置几乎总是模板写错了（SQL 里该用 TRUE/FALSE
        # 字面量或让它只出现在 {% if %} 条件里），静默渲染成 'True' 是个坑
        raise TemplateParamInvalid(
            "<value>", "布尔值不能直接输出到 SQL 字面量位置，请只在 {% if %} 条件中使用"
        )
    if isinstance(v, (_BareInt, _BareFloat)):
        # 无引号位置：自带分隔，与紧邻的模板文本无论如何拼不成新 token
        text = _numeric_literal(v)
        return f" ({text}) " if text.startswith("-") else f" {text} "
    if isinstance(v, (int, float)):
        return _numeric_literal(v)
    if v is None or isinstance(v, _Omitted):
        raise TemplateParamInvalid("<value>", "参数未提供，无法渲染到输出位置")
    if isinstance(v, (list, tuple, dict, set)):
        raise TemplateParamInvalid(
            "<value>",
            "数组/对象不能直接输出，只能作为 {% for %} 的迭代源（旧实现会渲染成 "
            "'[''a'', ''b'']' 这种垃圾字面量）",
        )
    return _escape_quotes(str(v))


# ---------------------------------------------------------------------------
# Jinja 环境
# ---------------------------------------------------------------------------

# 允许的 AST 节点。新增任何一项都等于扩大模板 DSL 的表达力，必须过代码评审。
_ALLOWED_NODES: frozenset[str] = frozenset(
    {
        "Template",
        "Output",
        "TemplateData",
        "For",
        "If",
        "Name",
        "Const",
        "Not",
        "And",
        "Or",
        "Compare",
        "Operand",
        "Getattr",  # 仅 loop.* —— 由 _check_getattr 收窄
    }
)

# 明确点名拒绝的构造 -> 拒绝原因。列出来是为了给运营可读的报错，
# 而不是让他们撞上一个 "节点 X 不在白名单里" 的黑话。
_REJECT_REASONS: dict[str, str] = {
    "Include": "禁止 {% include %}：模板不得引用外部文件",
    "Import": "禁止 {% import %}：模板不得引用外部文件",
    "FromImport": "禁止 {% from ... import %}：模板不得引用外部文件",
    "Extends": "禁止 {% extends %}：模板不得继承",
    "Block": "禁止 {% block %}：模板不支持继承体系",
    "Macro": "禁止 {% macro %}：模板不得定义宏",
    "CallBlock": "禁止 {% call %}",
    "Call": "禁止函数调用（含 range()、方法调用）——沙箱不拦普通方法调用，只能靠节点白名单",
    "Filter": "禁止过滤器 |xxx——过滤器可绕过 finalize 的 SQL 转义",
    "Assign": "禁止 {% set %}：派生变量会脱离 params_schema 的类型与白名单约束",
    "AssignBlock": "禁止 {% set %} 块",
    "With": "禁止 {% with %}",
    "Getitem": "禁止下标取值 x[...]",
    "Concat": "禁止字符串拼接 ~——拼接结果会绕过位置分类",
}


def build_env() -> SandboxedEnvironment:
    """构造渲染用的 Jinja 环境。

    每一项都有实测依据，勿凭直觉简化——尤其 ``globals.clear()``：不清的话
    ``{% for i in range(3) %}`` 是可用的（range 是 Jinja 默认全局）。
    """
    env = SandboxedEnvironment(
        loader=None,
        undefined=StrictUndefined,
        # 显式关闭：autoescape 是 HTML 转义，对 SQL 毫无用处且有害——会把值里的
        # 单引号变成 &#39; 从而破坏数据
        autoescape=False,
        finalize=sql_literal_body,
        # trim_blocks / lstrip_blocks 必须保持 False（Jinja 默认值）。
        # 实测：开 trim_blocks 会吃掉 {% endfor %} 后面的换行，把
        #   GROUP BY {% for c in cols %}{{ c }}{% endfor %}
        #   ORDER BY ...
        # 渲染成 "GROUP BY termORDER BY term" → SQL 解析失败。
        # SQL 里换行是有语法意义的分隔符，不是可以随便压缩的排版空白。
        trim_blocks=False,
        lstrip_blocks=False,
    )
    env.globals.clear()
    return env


# 只做 parse（不渲染）的环境：lint 与扫描器复用，不需要 finalize
_PARSE_ENV = SandboxedEnvironment(loader=None, undefined=StrictUndefined, autoescape=False)


def detect_mode(tpl_sql: str) -> str:
    """判定模板语法模式。

    两种模式**互斥**，不支持混用：给运营单一心智模型，也让审计扫描器能机械检查。
    legacy 模式完全不进 Jinja 编译器——这是"老模板零行为变化"的最强保证，也顺带
    避免 SQL 里出现 ``{{`` / ``{#`` 文本（如正则量词）被误当模板语法。
    """
    return "jinja" if _JINJA_DELIM_RE.search(tpl_sql or "") else "legacy"


# ---------------------------------------------------------------------------
# 静态检查（R1-R8）
# ---------------------------------------------------------------------------


def _schema_by_name(params_schema: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for entry in params_schema or []:
        if isinstance(entry, dict) and entry.get("name"):
            out[str(entry["name"])] = entry
    return out


def _names_in(node: nodes.Node) -> set[str]:
    """收集表达式里出现的变量名，**包含节点自身**。

    Jinja 的 ``find_all`` 只遍历后代、不含自身，而 ``{% if sku_filter %}`` 的 test
    恰好就是一个裸 ``Name`` 节点——直接用 find_all 会得到空集，让所有"单名条件"的
    守卫失效（R8 会把被正确守卫的数组误判成无守卫）。
    """
    out: set[str] = set()
    if isinstance(node, nodes.Name):
        out.add(node.name)
    out |= {n.name for n in node.find_all(nodes.Name)}
    return out


def _has_escape_prefix(text: str) -> bool:
    """R5：开引号前是 ``E`` / ``U&`` 之类前缀时，反斜杠会恢复转义能力。

    ``E'...'`` 里 ``\\'`` 是一个真正的单引号，于是"把 ' 加倍"的防护被击穿——实测
    可绕过谓词完成注入。判据：去掉结尾那个 ``'`` 之后，最后一个字符是 word 字符
    或 ``&`` 就拒。真实模板都是 ``= '`` / ``IN ('`` / ``, '``，全部满足。
    """
    body = text[:-1]
    return bool(body) and (body[-1].isalnum() or body[-1] == "_" or body[-1] == "&")


def _walk_check_nodes(node: nodes.Node, tpl_code: str) -> None:
    """R1/R2 的节点形状检查 + 拒绝构造点名。"""
    name = type(node).__name__
    if name in _REJECT_REASONS:
        raise TemplateUnsafe(tpl_code, "R1", _REJECT_REASONS[name])
    if name not in _ALLOWED_NODES:
        raise TemplateUnsafe(
            tpl_code, "R1", f"不支持的模板构造 {name}——模板 DSL 只允许 if / for / 变量输出"
        )
    if isinstance(node, nodes.Getattr):
        # Getattr 只放行 loop.xxx（loop.last / loop.index 等）
        target = node.node
        if not (isinstance(target, nodes.Name) and target.name == "loop"):
            raise TemplateUnsafe(
                tpl_code, "R1", "禁止属性访问——仅允许 {% for %} 内置的 loop.* "
            )
    for child in node.iter_child_nodes():
        _walk_check_nodes(child, tpl_code)


def _collect_loops(
    node: nodes.Node,
    tpl_code: str,
    guards: frozenset[str],
    out: dict[str, bool],
    targets: dict[str, str],
) -> None:
    """收集 ``{% for %}`` 的迭代源，并记录它是否被同名 ``{% if %}`` 包裹（R8）。

    ``guards`` 是当前位置外层所有 ``{% if %}`` 条件里出现过的名字。空数组在
    ``IN ()`` 位置会让 DuckDB 报 ParserException（sqlglot 实测**会放行**，兜不住），
    所以无 ``{% if %}`` 守卫的数组参数不允许为空——否则用户拿到的是一个语焉不详的
    BACKEND_SQL_ERROR。
    """
    if isinstance(node, nodes.If):
        inner = guards | frozenset(_names_in(node.test))
        for child in node.body:
            _collect_loops(child, tpl_code, inner, out, targets)
        for child in list(node.elif_) + list(node.else_):
            _collect_loops(child, tpl_code, guards, out, targets)
        return
    if isinstance(node, nodes.For):
        if not isinstance(node.iter, nodes.Name):
            raise TemplateUnsafe(
                tpl_code,
                "R2",
                "{% for %} 的迭代源只能是 params_schema 声明的数组参数名，"
                "不能是表达式或 range()",
            )
        src = node.iter.name
        # 同一参数被多处循环时，只要有一处无守卫就按无守卫处理（fail-closed）
        out[src] = out.get(src, True) and (src in guards)
        if isinstance(node.target, nodes.Name):
            targets[node.target.name] = src
    for child in node.iter_child_nodes():
        _collect_loops(child, tpl_code, guards, out, targets)


def _classify_output_positions(
    ast: nodes.Template, tpl_code: str
) -> tuple[set[str], set[str], set[str]]:
    """R3：把每个 ``{{ name }}`` 分成值位置 / 标识符位置。

    判据：看它**在同一个 Output 节点内**的前后 TemplateData 兄弟——前一个以 ``'``
    结尾且后一个以 ``'`` 开头即值位置，否则标识符位置。

    ``{% for c in cols %}{{ c }}`` 的 ``{{ c }}`` 自成一个 Output、无 TemplateData
    兄弟，因此归为标识符位置——这正是要的保守方向（引号跨 block 边界的写法同样归
    bare 并在之后报错，fail-closed）。

    返回 (bare 名字集, quoted 名字集, 出现过的全部名字)。
    """
    bare: set[str] = set()
    quoted: set[str] = set()
    seen: set[str] = set()
    for out_node in ast.find_all(nodes.Output):
        children = list(out_node.nodes)
        for idx, child in enumerate(children):
            if isinstance(child, nodes.TemplateData):
                continue
            if not isinstance(child, nodes.Name):
                raise TemplateUnsafe(
                    tpl_code,
                    "R1",
                    "{{ }} 里只能是 params_schema 声明的参数名或 {% for %} 循环变量，"
                    "不允许表达式、方法调用或过滤器",
                )
            seen.add(child.name)
            prev = children[idx - 1] if idx > 0 else None
            nxt = children[idx + 1] if idx + 1 < len(children) else None
            prev_txt = prev.data if isinstance(prev, nodes.TemplateData) else ""
            nxt_txt = nxt.data if isinstance(nxt, nodes.TemplateData) else ""
            if prev_txt.endswith("'") and nxt_txt.startswith("'"):
                if _has_escape_prefix(prev_txt):
                    raise TemplateUnsafe(
                        tpl_code,
                        "R5",
                        f"参数 {child.name} 位于 E'...' / U&'...' 这类转义字面量中，"
                        "其中反斜杠会恢复转义能力，单引号加倍的防护会被击穿；请改用普通 '...'",
                        snippet=prev_txt[-20:] + "{{ " + child.name + " }}" + nxt_txt[:20],
                    )
                quoted.add(child.name)
            else:
                bare.add(child.name)
    return bare, quoted, seen


def lint_template(
    tpl_sql: str, params_schema: list[dict[str, Any]] | None, *, template_code: str = "<inline>"
) -> TemplatePlan:
    """对模板正文做静态安全检查，返回渲染期要用的分析结论。

    三处复用同一份实现：渲染期（拒绝执行）、提案入库期（``asset_validation``，
    把不安全模板拦在入库时而不是等运行期）、审计扫描器。

    不安全时抛 ``TemplateUnsafe``；模板语法错抛 ``TemplateRenderFailed``。
    """
    tpl_sql = tpl_sql or ""
    declared = _schema_by_name(params_schema)
    mode = detect_mode(tpl_sql)

    if mode == "legacy":
        # legacy 模板不进 Jinja 编译器。它唯一需要的静态结论是"声明了哪些参数"，
        # 位置分类无意义（:name 只能出现在值位置——旧实现就是无条件字面量化）。
        return TemplatePlan(mode="legacy", value_params=frozenset(declared), declared=declared)

    if not declared:
        # Jinja 模板没有 schema 就无法判定哪些参数落标识符位置，也就无法安全渲染。
        # 这个检查必须早于节点白名单，否则报出来的是"未声明的参数 v"（R1），
        # 指向单个参数而不是"整份 schema 都没写"这个真正的根因。
        raise TemplateSchemaRequired(template_code)

    try:
        ast = _PARSE_ENV.parse(tpl_sql)
    except TemplateSyntaxError as exc:
        raise TemplateRenderFailed(
            template_code, f"Jinja2 语法错误（第 {exc.lineno} 行）：{exc.message}", kind="syntax"
        ) from exc

    _walk_check_nodes(ast, template_code)

    # loop_targets（循环变量 → 迭代源）与 loop_sources（迭代源 → 是否被同名 if 包裹）
    # 在同一趟 _collect_loops 里收集：它本来就要访问每个 For 节点。
    loop_targets: dict[str, str] = {}
    loop_sources: dict[str, bool] = {}
    _collect_loops(ast, template_code, frozenset(), loop_sources, loop_targets)

    bare, quoted, seen = _classify_output_positions(ast, template_code)

    # 循环变量回溯：{% for c in group_by_cols %}{{ c }} 里裸出现的是 c，但要约束的是
    # group_by_cols。不回溯就会漏掉最危险的那个参数。
    def _resolve(names: set[str]) -> set[str]:
        return {loop_targets.get(n, n) for n in names}

    # 裸位置上声明为数值类型的参数按值输出，不进标识符白名单。只看直接出现的参数名：
    # 循环变量回溯到的是数组参数，仍按标识符处理（fail-closed）。
    bare_numeric = {
        n
        for n in bare
        if n not in loop_targets
        and str((declared.get(n) or {}).get("type") or "string").lower() in _NUMERIC_TYPES
    }
    # 同一数值参数既在引号内又在引号外：值只能有一种形态（带分隔的裸数值放进引号里
    # 会变成 ' 5 '），按矛盾写法拒绝
    mixed = sorted(bare_numeric & quoted)
    if mixed:
        raise TemplateUnsafe(
            template_code,
            "R9",
            f"数值参数 {mixed[0]} 既出现在单引号内又出现在引号外；请统一成一种写法"
            "（数值推荐不加引号，如 INTERVAL {{ n }} MONTH）",
        )

    identifier_params = _resolve(bare - bare_numeric)
    # 同一参数若既出现在裸位置又出现在引号内，按**标识符**处理（fail-closed）：
    # 标识符位置的防护更严，误当值位置会漏掉白名单校验。
    value_params = (_resolve(quoted) | bare_numeric) - identifier_params

    # R1 收尾：输出与条件里用到的名字必须已声明（或是循环变量）
    cond_names: set[str] = set()
    for if_node in ast.find_all(nodes.If):
        cond_names |= _names_in(if_node.test)
    cond_names.discard("loop")
    for name in (seen | cond_names | set(loop_sources)) - set(loop_targets):
        if name not in declared:
            raise TemplateUnsafe(
                template_code,
                "R1",
                f"模板用到了未在 params_schema 声明的参数 {name}",
            )

    for name in sorted(identifier_params | value_params):
        spec = declared.get(name, {})
        ptype = str(spec.get("type") or "string")

        # R4 交叉校验。位置以 AST 为准（现网模板没有 identifier 声明，若要求先声明
        # 才能渲染，这个修复就修不动任何东西）；声明存在时校验它没写反。
        if "identifier" in spec:
            want_ident = bool(spec["identifier"])
            is_ident = name in identifier_params
            if want_ident and ptype.lower() in _NUMERIC_TYPES:
                raise TemplateUnsafe(
                    template_code,
                    "R4",
                    f"参数 {name} 声明为 identifier（列名），类型却是 {ptype}——"
                    "列名只能是字符串，这个参数无论传什么都会被拒",
                )
            if want_ident and not is_ident:
                raise TemplateUnsafe(
                    template_code,
                    "R4",
                    f"参数 {name} 声明为 identifier（列名），但在模板里被单引号包裹了——"
                    "那会渲染成常量字符串而不是列引用（静默错值）",
                )
            if not want_ident and is_ident:
                raise TemplateUnsafe(
                    template_code,
                    "R4",
                    f"参数 {name} 声明为值参数，但在模板里处于标识符位置（无引号）——"
                    "值位置的转义防护在这里无效，等于开了一个 SQL 注入点",
                )

        # R6：数组只能被 {% for %} 消费
        if ptype.lower() in ("array", "list") and name not in loop_targets.values() and name in seen:
            raise TemplateUnsafe(
                template_code,
                "R6",
                f"数组参数 {name} 不能直接 {{{{ {name} }}}} 输出，只能作为 {{% for %}} 的迭代源",
            )

    # R7：Jinja 模式下不得残留 :name。一次 finditer + 集合交，而不是按参数逐个全文
    # 正则扫（那是 O(参数数 × 模板长度)）。复用 _COLON_PARAM_RE——它的 (?<!:) 后顾
    # 正好避开 DuckDB 的 ::CAST；只与**已声明的参数名**取交，避免误伤 '12:30' 这类
    # 时间字面量。
    leftover = {m.group(1) for m in _COLON_PARAM_RE.finditer(tpl_sql)} & set(declared)
    if leftover:
        name = sorted(leftover)[0]
        raise TemplateUnsafe(
            template_code,
            "R7",
            f"Jinja 模式下不再替换 :{name}，会原样残留导致 SQL 解析失败；"
            f"请改写成 {{{{ {name} }}}}",
        )

    return TemplatePlan(
        mode="jinja",
        identifier_params=frozenset(identifier_params),
        value_params=frozenset(value_params),
        bare_numeric_params=frozenset(bare_numeric),
        loop_sources=loop_sources,
        declared=declared,
    )


# ---------------------------------------------------------------------------
# 参数解析与校验
# ---------------------------------------------------------------------------


def _reject_unknown_params(
    params: dict[str, Any], declared: dict[str, dict[str, Any]], template_code: str
) -> None:
    """拒绝 params_schema 未声明的 key。

    静默丢弃是历史脏角（``asset_validation`` 里有同样口径的注释）：typo 出来的 key
    会表现为"参数没生效"，而不是一个指向 typo 的报错，排查成本极高。
    ``declared`` 为空时跳过——那是"模板无参数声明"的合法状态（legacy 老模板）。
    """
    if not declared:
        return
    unknown = sorted(set(params) - set(declared))
    if unknown:
        raise TemplateParamInvalid(
            unknown[0],
            f"模板未声明该参数（未声明的参数：{', '.join(unknown)}）",
            allowed=list(declared),
            template_code=template_code,
        )


def resolve_params(
    params: dict[str, Any] | None,
    plan: TemplatePlan,
    policy: RenderPolicy,
    *,
    template_code: str = "<inline>",
) -> dict[str, Any]:
    """校验入参并组装渲染上下文。

    校验顺序与客户端 ``vangogh_run_method._validate_params`` 一致：
    未声明的 key → 必填缺失 → 类型。顺序有意义：typo 出来的 key 应该先被点名，
    而不是被后面的"缺必填"掩盖。
    """
    params = dict(params or {})
    declared = plan.declared

    # 1) 未声明的 key。静默丢弃会让 typo 表现为"参数没生效"，排查成本极高
    if policy.strict_unknown_params:
        _reject_unknown_params(params, declared, template_code)

    ctx: dict[str, Any] = {}
    for name, spec in declared.items():
        ptype = str(spec.get("type") or "string")
        required = bool(spec.get("required"))

        if name in params:
            value = params[name]
        elif "default" in spec:
            value = spec["default"]
        elif required:
            raise _missing_param(name, spec, template_code)
        elif ptype == "array":
            # 数组缺省给空列表：{% if lst %} 判假、{% for %} 空转，语义自然
            value = []
        else:
            ctx[name] = OMITTED
            continue

        # 2) 类型
        expected = TYPE_MAP.get(ptype.lower())
        if expected is not None:
            _check_type(value, expected, ptype, name, template_code)

        if isinstance(value, list):
            if len(value) > policy.max_array_items:
                raise TemplateParamInvalid(
                    name,
                    f"数组元素数 {len(value)} 超过上限 {policy.max_array_items}",
                    template_code=template_code,
                )
            items_type = str(spec.get("items_type") or "string")
            item_expected = TYPE_MAP.get(items_type.lower())
            if item_expected is not None:
                for item in value:
                    _check_type(
                        item, item_expected, items_type, name, template_code, is_item=True
                    )
            # R8：无 {% if %} 守卫的数组不允许为空，否则渲染出 IN () —— sqlglot 放行、
            # DuckDB 才报错，用户会拿到一个和真实原因无关的 BACKEND_SQL_ERROR
            if not value and plan.loop_sources.get(name) is False:
                raise TemplateParamInvalid(
                    name,
                    "该数组参数在模板里未被 {% if %} 包裹，为空会渲染出 IN () 导致 SQL 语法错误；"
                    "请至少传一个元素",
                    template_code=template_code,
                )

        # 2.5) 值位置的可选值：声明了 enum 就必须落在里面。不校验的话，传错的值（如把
        # operations 写成 ops）会原样进 SQL，命中模板里的 else 分支，静默按另一个口径出数。
        # 标识符位置的 enum 在第 4 步按白名单校验（还要扣禁列），这里不重复。
        if name not in plan.identifier_params:
            _check_enum(name, value, spec, template_code)

        # 3) 无引号数值：包成子类，finalize 据此补分隔
        if name in plan.bare_numeric_params:
            value = _BareFloat(value) if isinstance(value, float) else _BareInt(value)

        # 4) 标识符位置：白名单校验（值位置靠 finalize 转义，不走这里）
        if name in plan.identifier_params:
            allowed = _identifier_whitelist(spec, policy, name, template_code)
            candidates = value if isinstance(value, list) else [value]
            for cand in candidates:
                if isinstance(cand, _Omitted):
                    continue
                _check_identifier(cand, allowed, name, template_code)

        ctx[name] = value

    return ctx


def _check_enum(name: str, value: Any, spec: dict[str, Any], template_code: str) -> None:
    """参数声明了 enum 时，取值（数组则逐个元素）必须在可选值内。按字符串比较，与录入校验一致。"""
    enum = spec.get("enum")
    if not isinstance(enum, list) or not enum:
        return
    allowed = [str(x) for x in enum]
    for cand in value if isinstance(value, list) else [value]:
        if isinstance(cand, _Omitted):
            continue
        if str(cand) not in allowed:
            raise TemplateParamInvalid(
                name,
                f"取值 {cand!r} 不在可选值内",
                allowed=allowed,
                template_code=template_code,
            )


def _check_type(
    value: Any,
    expected: tuple[type, ...],
    type_label: str,
    name: str,
    template_code: str,
    *,
    is_item: bool = False,
) -> None:
    """浅类型校验。判定规则与客户端 vangogh_run_method._validate_params 逐字对齐。

    bool 必须单独判：Python 里 True 是 int 的实例，不排除的话 ``{"n": True}`` 会静默
    通过 ``type: integer`` 的校验并渲染成 ``'True'``。
    """
    where = "数组元素" if is_item else "参数"
    if isinstance(value, bool) and bool not in expected:
        raise TemplateParamInvalid(
            name, f"{where}类型应为 {type_label}，实际 bool", template_code=template_code
        )
    if not isinstance(value, expected):
        raise TemplateParamInvalid(
            name,
            f"{where}类型应为 {type_label}，实际 {type(value).__name__}",
            template_code=template_code,
        )


def _identifier_whitelist(
    spec: dict[str, Any], policy: RenderPolicy, name: str, template_code: str
) -> frozenset[str]:
    """标识符参数的有效白名单。

    参数自带 ``enum`` 时以 enum 为准（经运营审核，可信度高于表元数据），
    **不与列宇宙取交集**——取交集会让"表元数据漏登记某列"这种治理债直接变成取数
    故障。但禁列从两边都扣，这条不商量。
    """
    enum = spec.get("enum")
    if isinstance(enum, list) and enum:
        return frozenset(str(x) for x in enum) - policy.denied_identifiers
    allowed = policy.allowed_identifiers
    if not allowed:
        raise TemplateIdentifierWhitelistUnavailable(name, template_code=template_code)
    return allowed


def _check_identifier(
    cand: Any, allowed: frozenset[str], name: str, template_code: str
) -> None:
    if not isinstance(cand, str):
        raise TemplateParamInvalid(
            name, f"标识符（列名）必须是字符串，实际 {type(cand).__name__}",
            template_code=template_code,
        )
    # 字符集是第一道：它单独就挡掉了所有含空格/括号/逗号的注入载荷
    if not _IDENT_RE.match(cand):
        raise TemplateParamInvalid(
            name,
            f"{cand!r} 不是合法的列名（只允许字母/数字/下划线/中文，且不超过 64 字符）",
            template_code=template_code,
        )
    if cand not in allowed:
        raise TemplateParamInvalid(
            name, f"列名 {cand!r} 不在当前角色可用的列白名单内",
            allowed=list(allowed), template_code=template_code,
        )


# ---------------------------------------------------------------------------
# 渲染入口
# ---------------------------------------------------------------------------


def _render_legacy(
    tpl_sql: str,
    params: dict[str, Any],
    plan: TemplatePlan,
    *,
    template_code: str,
    strict: bool,
) -> str:
    """``:name`` → 安全字面量。与旧实现语义一致，但修掉三个既有缺陷。

    单次正则回调替换（而非逐参数 str.replace）消除前缀碰撞；未提供的已声明参数
    显式报错而不是原样残留（残留会一路走到 validate_sql，得到一个指向错地方的
    SQL_PARSE_FAILED——这次故障的排查成本已经证明了它的代价）。
    """
    declared = plan.declared
    if strict:
        _reject_unknown_params(params, declared, template_code)
    for key, value in params.items():
        if key in declared:
            _check_enum(key, value, declared[key], template_code)

    def _sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key in params:
            value = params[key]
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                # 负数加括号：x -:n 遇 n=-5 否则会拼成 x --5，后半行变注释
                text = _numeric_literal(value, key, template_code)
                return f"({text})" if text.startswith("-") else text
            return "'" + _escape_quotes(str(value), key, template_code) + "'"
        if key in declared:
            raise _missing_param(key, declared[key], template_code)
        # 未声明也未提供：可能是 ::CAST 之外的巧合文本，保持旧行为原样返回
        return m.group(0)

    return _COLON_PARAM_RE.sub(_sub, tpl_sql)


def _missing_param(name: str, spec: dict[str, Any], template_code: str) -> TemplateParamInvalid:
    """缺必填参数：直接告诉模型该补什么（类型、含义、可选值），不讲渲染实现细节。"""
    reason = f"缺少必填参数（{spec.get('type') or 'string'}）"
    if spec.get("description"):
        reason += f"：{spec['description']}"
    if spec.get("enum"):
        reason += "；可选值：" + "、".join(str(v) for v in list(spec["enum"])[:20])
    return TemplateParamInvalid(name, reason, template_code=template_code)


# 模板分析 + 编译的缓存。输入是 (正文, params_schema)，两者在模板版本内不可变，
# 输出完全确定，所以可以安全跨请求共享。
#
# 为什么值得做：实测一个 55 个 Jinja 构造的现网模板，lint 2.1ms + 编译 2.8ms，
# 占 render_sql 端到端耗时的 99%（渲染本身只有 0.017ms）。而 Jinja 的
# Environment.from_string **不走** Environment.cache（只有 get_template 走），
# 没有任何隐式缓存兜底——同一份正文每次请求都被解析两遍（lint 一遍、编译内部一遍）。
#
# 缓存值只放 (plan, Template) 这两个纯粹由模板正文决定的对象。**绝不要**在这里
# 缓存捕获了 policy / acl / session 的闭包或 partial——那会让几百个列名的 frozenset、
# RoleACL、甚至整个 AsyncSession（连着它的 identity map）被按"角色数 × 模板数"
# 钉死在进程里，是一个真实的内存泄漏。
_ANALYZE_CACHE_SIZE = 256

# 渲染环境跨请求共享：finalize 在构造时固定、globals 已清空，无按请求变化的状态。
# 构造本身很便宜（实测 0.002ms），共享的真正目的是给编译产物一个稳定的挂载点。
_RENDER_ENV = build_env()


@lru_cache(maxsize=_ANALYZE_CACHE_SIZE)
def _analyze_cached(
    tpl_sql: str, schema_json: str, template_code: str
) -> tuple[TemplatePlan, Template | None]:
    schema = json.loads(schema_json) if schema_json else []
    plan = lint_template(tpl_sql, schema, template_code=template_code)
    compiled = _RENDER_ENV.from_string(tpl_sql) if plan.mode == "jinja" else None
    return plan, compiled


def analyze(
    tpl_sql: str,
    params_schema: list[dict[str, Any]] | None,
    *,
    template_code: str = "<inline>",
) -> tuple[TemplatePlan, Template | None]:
    """``lint_template`` + Jinja 编译的带缓存版本。

    抛错路径不进缓存（``lru_cache`` 不缓存异常），所以不安全模板每次都会重新报错、
    错误信息里的 template_code 始终正确。
    """
    schema_json = json.dumps(params_schema or [], sort_keys=True, default=str)
    return _analyze_cached(tpl_sql or "", schema_json, template_code)


def identifier_whitelist_needed(plan: TemplatePlan) -> bool:
    """这次渲染是否真的需要"角色可见列"白名单。

    调用方（``query_service.render_template``）据此决定要不要去查 tables_meta：
    legacy 模板与"标识符参数全都自带 enum"的模板都不需要，白查一次是纯浪费。
    """
    if plan.mode != "jinja":
        return False
    return any(
        not (plan.declared.get(name) or {}).get("enum") for name in plan.identifier_params
    )


def render_sql(
    tpl_sql: str,
    params: dict[str, Any] | None,
    params_schema: list[dict[str, Any]] | None,
    policy: RenderPolicy,
    *,
    template_code: str = "<inline>",
) -> str:
    """渲染 sql_template 正文。渲染结果仍会经 ``validate_sql`` 二次检查。"""
    tpl_sql = tpl_sql or ""

    # 降级闸门先判：出事时运维要能一刀切掉 Jinja 路径，不受模板本身状态影响
    if detect_mode(tpl_sql) == "jinja" and not policy.jinja_enabled:
        raise TemplateEngineDisabled(template_code)

    plan, compiled = analyze(tpl_sql, params_schema, template_code=template_code)

    if plan.mode == "legacy":
        return _render_legacy(
            tpl_sql,
            dict(params or {}),
            plan,
            template_code=template_code,
            strict=policy.strict_unknown_params,
        )

    ctx = resolve_params(params, plan, policy, template_code=template_code)

    assert compiled is not None  # plan.mode == "jinja" 时 analyze 必然编译出模板
    try:
        rendered: str = compiled.render(**ctx)
    except TemplateParamInvalid as exc:
        # finalize 里抛出的 <value> 占位错误：补上真实参数名无从得知（finalize 拿不到
        # 上下文），但至少把模板 code 带上，便于定位
        exc.details = {**(exc.details or {}), "template_code": template_code}
        raise
    except UndefinedError as exc:
        raise TemplateRenderFailed(
            template_code, f"模板用到了未提供的变量：{exc}", kind="undefined"
        ) from exc
    except SecurityError as exc:
        raise TemplateRenderFailed(
            template_code, f"模板触发沙箱限制：{exc}", kind="sandbox"
        ) from exc
    # 语法错不在这里处理：lint_template 已用同一个 parser 解析过同一份源码并抛出
    # 同样的 TemplateRenderFailed(kind="syntax")，from_string 不可能再抛一次。
    # 也不要加宽泛的 `except TypeError`——它会把我们自己代码里的真 TypeError 包装成
    # 400 返回给调用方，把 500 掩盖掉。

    if len(rendered) > policy.max_rendered_chars:
        raise TemplateParamInvalid(
            "<rendered>",
            f"渲染结果 {len(rendered)} 字符超过上限 {policy.max_rendered_chars}",
            template_code=template_code,
        )
    return rendered
