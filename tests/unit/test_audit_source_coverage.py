"""写审计出口的登记表：新增写点必须声明它属于哪一类来源。

为什么需要这道门禁：来源判定（``common/audit_source``）看的是 ``data_app_id`` /
``tool`` / ``token_hash`` 三样东西，而写审计的地方散落在 9 个函数里。任何一处
新写点忘了带身份列、又没把 tool 登记进 ``ADMIN_TOOL_PREFIXES``，产生的行就会
静默落进 UNKNOWN 桶——不报错，只是从所有分析口径里消失。

本测试实际抓到过 ``role_pack.operator_bind``：它写 ``token_hash=None`` 且
details 里有 actor，行级 classify 判 ADMIN，但聚合层的 sa_conds 不看 details，
判成了 UNKNOWN。两层分叉，正是本模块要消灭的那种。

登记表用 (模块相对路径, 外层函数名) 作 key。改动写点的位置不会让测试红，
新增或删除一个写点才会——那时作者必须回到这里说明新行的来源归属。
"""
from __future__ import annotations

import ast
import pathlib

import pytest

from vangogh.common.audit_source import CallSource, classify

_SRC = pathlib.Path(__file__).resolve().parents[2] / "src" / "vangogh"
_AUDIT_SINKS = {"write_audit", "AuditLog"}

#: (相对路径, 函数名) -> 该写点产生的行属于哪一类来源，以及为什么。
#: 值是 CallSource 或 None（None = 通用写入函数，来源由调用方传入的列决定）。
KNOWN_AUDIT_WRITERS: dict[tuple[str, str], tuple[CallSource | None, str]] = {
    ("gateway/audit.py", "write_audit"): (
        None,
        "通用写入函数，来源取决于调用方给的 data_app_id / token_hash / tool",
    ),
    ("gateway/tool_audit.py", "_write"): (
        CallSource.CLIENT,
        "MCP 工具的统一包装层（invoke_tool 调它写审计），token_hash 恒来自客户端 ctx",
    ),
    ("gateway/query_service.py", "run_guarded_select"): (
        None,
        "取数主链路，三条通道共用：客户端 MCP / 对外应用 / 后台试跑",
    ),
    ("gateway/external_api/_audit.py", "audit_api_call"): (
        CallSource.DATA_APP,
        "对外 /api/v1 元数据接口的包装层，data_app_id 恒来自 ApiKeyCtx",
    ),
    ("gateway/mcp_handlers.py", "_add_submit_feedback_audit"): (
        CallSource.CLIENT,
        "submit_feedback 是客户端调用；details 里的 actor 是提交者本人，不是运营",
    ),
    ("admin/routes/introspect.py", "_audited_admin_call"): (
        CallSource.ADMIN,
        "introspect 域 admin 动作的统一审计包装：admin.duckdb.query / "
        "admin.data_source.health / admin.data_source.sync_tables，均命中 admin. 白名单",
    ),
    ("admin/services/remote_source_svc.py", "auto_sync_source"): (
        CallSource.ADMIN,
        "远程数据源表结构周期重同步（admin 进程后台任务），"
        "tool='admin.data_source.auto_sync' 命中 admin. 白名单",
    ),
    ("admin/services/change_proposal_svc.py", "apply_proposal"): (
        CallSource.ADMIN,
        "提案合入，tool='change_proposal.apply' 命中白名单",
    ),
    ("admin/services/feedback_approval_svc.py", "_audit"): (
        CallSource.ADMIN,
        "反馈审批动作，tool 均为 feedback.*；刻意不写 token_hash（那是提交者的）",
    ),
    ("admin/services/role_pack_operator_svc.py", "_add_bind_audit"): (
        CallSource.ADMIN,
        "角色包绑定/解绑运营，tool 为 role_pack.* 命中白名单",
    ),
}


def _callee(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _discover() -> set[tuple[str, str]]:
    """扫出全部写审计出口，返回 (相对路径, 外层函数名) 集合。"""
    found: set[tuple[str, str]] = set()
    for py in sorted(_SRC.rglob("*.py")):
        src = py.read_text()
        if not any(sink + "(" in src for sink in _AUDIT_SINKS):
            continue
        rel = py.relative_to(_SRC).as_posix()
        tree = ast.parse(src)
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and _callee(node.func) in _AUDIT_SINKS:
                    found.add((rel, fn.name))
    return found


def test_no_unregistered_audit_write_site():
    """写审计的出口集合必须与登记表一致。

    多出来的：新写点没登记，先想清楚它产生的行属于哪一类来源。
    少掉的：写点被删了，把登记也删掉。
    """
    found = _discover()
    registered = set(KNOWN_AUDIT_WRITERS)
    unregistered = found - registered
    stale = registered - found
    assert not unregistered, (
        "发现未登记的写审计出口，请在 KNOWN_AUDIT_WRITERS 里声明它的来源归属："
        f"{sorted(unregistered)}"
    )
    assert not stale, f"登记表里有已不存在的写点，请删除：{sorted(stale)}"


def _tool_literals(path: str) -> list[str]:
    """模块内所有能静态确定的 tool 值（含 f-string 前缀）。

    扫整个模块而不是单个函数：``feedback_approval_svc._audit`` 与
    ``role_pack_operator_svc._add_bind_audit`` 的 tool 都由调用点传进来，
    只看写点所在的函数体是找不到字面量的。
    """
    tree = ast.parse((_SRC / path).read_text())
    tools: list[str] = []

    def take(node: ast.AST) -> None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            tools.append(node.value)
        elif isinstance(node, ast.JoinedStr) and node.values:
            head = node.values[0]
            if isinstance(head, ast.Constant) and isinstance(head.value, str):
                tools.append(head.value)

    # 模块内哪些函数的第几个位置参数叫 tool —— role_pack_operator_svc 就是
    # 用位置实参传的，只认关键字会漏掉它，门禁会变成一句空话。
    tool_arg_pos: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names = [a.arg for a in node.args.args]
            if "tool" in names:
                tool_arg_pos[node.name] = names.index("tool")

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            # tool=... 关键字实参（写点自身，或传给辅助函数的）
            for kw in node.keywords:
                if kw.arg == "tool":
                    take(kw.value)
            # tool 作为位置实参
            pos = tool_arg_pos.get(_callee(node.func) or "")
            if pos is not None and len(node.args) > pos:
                take(node.args[pos])
        # tool = ... 变量赋值
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "tool" for t in node.targets
        ):
            take(node.value)
    return tools


@pytest.mark.parametrize(
    "site",
    [s for s, (src, _) in KNOWN_AUDIT_WRITERS.items() if src is CallSource.ADMIN],
    ids=lambda s: f"{s[0]}::{s[1]}",
)
def test_admin_write_sites_have_a_whitelisted_tool_prefix(site):
    """声明为 ADMIN 的写点，其 tool 字面量必须真的命中白名单。

    只看 tool 不看 details.actor —— 聚合层（sa_conds）就是这么判的，
    只靠 actor 的话行级与聚合层会再次分叉，那正是本次修复的病灶。
    """
    path, fn_name = site
    tools = _tool_literals(path)
    assert tools, f"{path}::{fn_name} 找不到任何 tool 字面量，门禁失效了"
    for tool in tools:
        got = classify(data_app_id=None, token_hash=None, actor=None, tool=tool)
        assert got is CallSource.ADMIN, (
            f"{path}::{fn_name} 的 tool={tool!r} 未命中 ADMIN_TOOL_PREFIXES，"
            f"聚合层会把它算成 {got}"
        )


def test_feedback_audit_does_not_carry_submitter_token():
    """反馈审批行不得写 token_hash。

    那一列是**提交者**的，写进去就会让整行被判成 client，运营每点一次采纳都
    混进「用户调用量」和「活跃分析师」。提交者身份放 details 里追溯。
    """
    src = (_SRC / "admin/services/feedback_approval_svc.py").read_text()
    tree = ast.parse(src)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if fn.name != "_audit":
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and _callee(node.func) in _AUDIT_SINKS:
                kw = next((k for k in node.keywords if k.arg == "token_hash"), None)
                assert kw is not None, "token_hash 必须显式写成 None，而不是省略"
                assert isinstance(kw.value, ast.Constant) and kw.value.value is None, (
                    "反馈审批行不得写 token_hash（那是提交者的，不是操作者的）"
                )
            return
