#!/usr/bin/env python3
"""把本机缓存的角色包生成为插件目录里的角色技能（会话启动钩子调用）。

为什么放插件目录：以前写进「当前项目」的 ``.claude/skills/<角色>/``，用户在几个项目里用过
就有几套副本，角色下线也不删，还会混进项目的 git 状态。现在统一写到
``<插件目录>/skills/vangogh-role-<角色编码>/``（插件装在 ``~/.vangogh/plugin``），全机只有一套：

- 技能名是 ``vangogh:<角色编码>``（插件技能自带插件前缀）；
- 每次会话按缓存全量同步：下线的角色整目录删掉，角色里不再有的文件也删掉；
- 每个生成的目录放 ``.vangogh-generated`` 标记，只删带标记的，不会误删插件自带技能。

纯标准库；被 hooks/session-start.sh 以模块方式 import，也可单独运行：
    python3 role_skills.py <cache_dir> <plugin_dir> [shared_dir]
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

SKILL_PREFIX = "vangogh-role-"
MARKER = ".vangogh-generated"


def _shared_import(shared_dir: str):
    if shared_dir and shared_dir not in sys.path:
        sys.path.insert(0, shared_dir)
    from materialize_methods import materialize_role_methods  # type: ignore
    from vangogh_ids import filter_valid  # type: ignore

    return filter_valid, materialize_role_methods


def skill_dir_name(role: str) -> str:
    return SKILL_PREFIX + role


def method_python() -> str:
    """写进技能说明的解释器：非 Windows 一律字面量 python3（和免审条目逐字一致），Windows 用当前解释器。"""
    return "python3" if os.name != "nt" else sys.executable


def method_command(skill_dir: Path, python: str | None = None) -> str:
    """分析脚本的完整调用前缀。用绝对路径：模型的当前目录是项目目录，相对路径找不到脚本。

    render_mcp_config.py 的免审条目按同一前缀生成（Bash 规则是字面前缀匹配），改这里要一起改。
    """
    return f'{python or method_python()} "{skill_dir / "methods" / "run.py"}"'


def export_command(plugin_dir: Path, python: str | None = None) -> str:
    """导出明细命令的调用前缀（注入给模型）；免审条目按同一前缀生成，改这里要一起改。"""
    return f'{python or method_python()} "{plugin_dir.resolve() / "scripts" / "_shared" / "vangogh_export.py"}"'


def load_packs(cache_dir: Path) -> list[dict]:
    """缓存里的角色包；「什么算已缓存角色」统一由 list_cached_roles.iter_cached_packs 定义。"""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    from list_cached_roles import iter_cached_packs  # type: ignore

    return iter_cached_packs(str(cache_dir))


def _write(path: Path, text: str, keep: set[Path]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_text(encoding="utf-8", errors="replace") != text:
        path.write_text(text, encoding="utf-8")
    keep.add(path)


LOCAL_HEADING = "## 本机说明"


def _skill_md(pack: dict, skill_dir: Path, local_context: str = "") -> str:
    """角色技能正文。local_context 是本机在会话启动时生成的内容（取数偏好、导出命令、待处理提示），
    放在最后一段：这些东西只在用到本角色时才需要给模型看，所以不放进会话启动注入。"""
    role = pack["role"]
    lines = [
        "---",
        f"name: {role}",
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
        f"- `methods/`: executable analysis scripts; run via `{method_command(skill_dir)} <method_id> '<params_json>'`.",
        "- `workflows/`: role-specific workflows.",
        "",
    ]
    if local_context.strip():
        lines += [
            LOCAL_HEADING,
            "",
            "以下内容由本机 vangogh 客户端在会话启动时生成，只在用本角色取数分析时适用。",
            "",
            local_context.strip(),
            "",
        ]
    return "\n".join(lines).rstrip() + "\n"


def _sql_readme(sql_tpls: list[dict]) -> str:
    lines = [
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
            # 判据与平台的 template_render.detect_mode 一致（含 {# 注释 #}）。
            tpl_sql = t.get("sql", "") or ""
            jinja = any(d in tpl_sql for d in ("{{", "{%", "{#"))

            def _one(p: dict, jinja: bool = jinja) -> str:
                ph = f"{{{{ {p['name']} }}}}" if jinja else f":{p['name']}"
                bits = [p.get("description") or p.get("type", "")]
                if p.get("enum"):
                    bits.append("可选值: " + "/".join(str(x) for x in p["enum"]))
                if p.get("default") is not None:
                    bits.append(f"默认: {json.dumps(p['default'], ensure_ascii=False)}")
                if p.get("required"):
                    bits.append("必填")
                return f"`{ph}`（{'；'.join(b for b in bits if b)}）"

            # 缺 name 的脏参数跳过：一条坏数据不能让整个会话失去角色说明。
            named = [p for p in t["params"] if isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"]]
            if named:
                params_desc = "  参数：" + ", ".join(_one(p) for p in named)
        lines += [f"## {t.get('name', t['id'])}（id: `{t['id']}`）", "", f"```sql\n{t.get('sql', '')}\n```"]
        if params_desc:
            lines.append(params_desc)
        lines.append("")
    return "\n".join(lines)


def _prune_dir(directory: Path, keep: set[Path]) -> None:
    """删掉目录里这次没写到的文件（角色里不再有的工作流、参考文件等）。methods/ 另有自己的清理。"""
    if not directory.is_dir():
        return
    for path in directory.rglob("*"):
        if path.is_file() and path not in keep and path.relative_to(directory).parts[0] != "methods":
            path.unlink()


def write_role(skill_dir: Path, pack: dict, shared_dir: str, filter_valid, materialize,
               local_context: str = "") -> None:
    keep: set[Path] = set()
    skill_dir.mkdir(parents=True, exist_ok=True)
    _write(skill_dir / MARKER, "generated by vangogh scripts/role_skills.py; do not edit\n", keep)
    _write(skill_dir / "SKILL.md", _skill_md(pack, skill_dir, local_context), keep)

    refs = pack.get("references") or {}
    for key, filename in (("tables_md", "tables.md"), ("metrics_md", "metrics.md"), ("methods_md", "methods.md")):
        if refs.get(key):
            _write(skill_dir / "references" / filename, refs[key], keep)

    sql_tpls = [t for t in pack.get("sql_templates") or [] if isinstance(t, dict) and t.get("id")]
    if sql_tpls:
        _write(skill_dir / "sql-examples" / "README.md", _sql_readme(sql_tpls), keep)

    # 工作流 id 会拼进文件名，先校验
    for r in filter_valid(pack.get("workflows"), "id", "工作流编号"):
        _write(skill_dir / "workflows" / f"{r['id']}.md", r.get("workflow_md", ""), keep)

    _prune_dir(skill_dir, keep)
    materialize(skill_dir / "methods", pack.get("methods"), Path(shared_dir) / "vangogh_run_method.py")


def sync_role_skills(cache_dir: Path, plugin_dir: Path, shared_dir: str, local_context: str = "") -> list[dict]:
    """按缓存全量同步插件目录里的角色技能，返回本次生效的角色包列表。

    local_context 写进每个角色 SKILL.md 末尾的「本机说明」段。"""
    filter_valid, materialize = _shared_import(shared_dir)
    packs = load_packs(cache_dir)
    skills_root = plugin_dir / "skills"
    wanted = {skill_dir_name(p["role"]) for p in packs}
    if skills_root.is_dir():
        for child in skills_root.iterdir():
            # 只删我们生成的（带标记）且已下线的角色；插件自带技能没有标记，不会动
            if (child.name.startswith(SKILL_PREFIX) and child.is_dir() and not child.is_symlink()
                    and (child / MARKER).is_file() and child.name not in wanted):
                shutil.rmtree(child, ignore_errors=True)
    for pack in packs:
        try:
            write_role(skills_root / skill_dir_name(pack["role"]), pack, shared_dir, filter_valid, materialize,
                       local_context)
        except Exception as exc:  # noqa: BLE001 - 一个角色的数据有问题，只丢这个角色的技能文件
            sys.stderr.write(f"[vangogh] 写角色技能 {pack['role']} 失败：{type(exc).__name__}: {exc}\n")
    remember_roles(cache_dir.parent, [p["role"] for p in packs])
    return packs


def remember_roles(vangogh_home: Path, roles: list[str]) -> None:
    """记下这台机器下发过哪些角色编码，清理旧版散落在项目里的副本时用来认出它们。"""
    path = vangogh_home / "known-roles"
    try:
        known = set(path.read_text(encoding="utf-8").split()) if path.is_file() else set()
    except OSError:
        known = set()
    merged = known | set(roles)
    if merged != known:
        try:
            path.write_text("\n".join(sorted(merged)) + "\n", encoding="utf-8")
        except OSError:
            pass


def known_roles(vangogh_home: Path) -> set[str]:
    path = vangogh_home / "known-roles"
    try:
        return set(path.read_text(encoding="utf-8").split())
    except OSError:
        return set()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.stderr.write("usage: role_skills.py <cache_dir> <plugin_dir> [shared_dir]\n")
        sys.exit(64)
    here = Path(__file__).resolve().parent
    default_shared = next(
        (str(c) for c in (here / "_shared", here.parent.parent.parent / "_shared") if (c / "vangogh_ids.py").is_file()),
        "",
    )
    done = sync_role_skills(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else default_shared)
    print(" ".join(p["role"] for p in done))
