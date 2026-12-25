"""Read and materialize the roles granted by the data gateway."""

import hashlib
import json
import os
import re
import shutil
import socket
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from local_config import HOME, ROOT, WINDOWS, WINDOWS_USAGE, atomic_write, plugin_command, read_text

CACHE = HOME / "cache/codex"
# 按接口区分超时：角色包可能几百 KB，3 秒常常下不完；其余接口都是小响应。
ROLE_PACK_TIMEOUT = 30
DEFAULT_TIMEOUT = 8
# vangogh-ask 输出的上限。会话启动钩子不再注入这段内容（只注入一句常驻说明，见 vangogh_codex.py 的 RESIDENT）。
CONTEXT_BUDGET = 4000
PREFS_BUDGET = 1500
# Python 3.9 中 socket.timeout 不是 TimeoutError 的子类（3.10 起才合并）。
NETWORK_ERRORS = (URLError, TimeoutError, socket.timeout)
# 角色编码会拼进技能目录名：与 plugins/_shared/vangogh_ids.py 的 ID_RE 同一规则
ROLE_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\Z")
SKILL_PREFIX = "vangogh-role-"
SKILL_MARKER = ".vangogh-generated"
SKILL_NAME_MAX = 64
SKILL_DESCRIPTION_MAX = 200
METHOD_ID = re.compile(r"[\w-][\w.-]{0,127}\Z", flags=re.ASCII)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def plugin_version():
    try:
        return json.loads(read_text(ROOT / ".codex-plugin/plugin.json")).get("version") or "dev"
    except (ValueError, AttributeError):
        return "dev"


def request(url, secret="", payload=None, *, doctor=False, timeout=DEFAULT_TIMEOUT):
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        # 带真实插件版本，网关审计里能看出用户跑的哪一版
        "User-Agent": f"vangogh-{'doctor-codex' if doctor else 'codex'}/{plugin_version()}",
    }
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    with build_opener(NoRedirect).open(Request(url, data=data, headers=headers), timeout=timeout) as response:
        return json.load(response)


def get_tool(url, secret, name, payload):
    target = f"{url}/mcp/v1/{name}"
    timeout = ROLE_PACK_TIMEOUT if name == "get_role_pack" else DEFAULT_TIMEOUT
    try:
        return request(target, secret, payload, timeout=timeout)
    except HTTPError as error:
        if error.code != 429:
            raise
        retry_after = error.headers.get("Retry-After", "1")
        if not retry_after.isdecimal() or int(retry_after) > 3:
            raise
        time.sleep(max(1, int(retry_after)))
    return request(target, secret, payload, timeout=timeout)


def connection_cache(url, secret):
    key = hashlib.sha256(f"{url}\0{secret}".encode()).hexdigest()
    return CACHE / key


def role_dir(cache, code):
    return cache / "roles" / hashlib.sha256(code.encode()).hexdigest()


def materialize(path, pack, shared):
    from materialize_methods import materialize_role_methods

    methods = [method for method in pack.get("methods", []) if METHOD_ID.fullmatch(method["id"])]
    materialize_role_methods(path / "methods", methods, shared / "vangogh_run_method.py")
    for name, value in (pack.get("references") or {}).items():
        if name in {"metrics_md", "tables_md", "methods_md"}:
            atomic_write(path / "references" / (name[:-3] + ".md"), value or "")
    for category, key, extension in (("sql_templates", "sql", "sql"), ("workflows", "workflow_md", "md")):
        directory = path / category
        written = set()
        for entry in pack.get(category, []):
            name = hashlib.sha256(entry["id"].encode()).hexdigest()
            asset = directory / f"{name}.{extension}"
            atomic_write(asset, entry.get(key) or "")
            written.add(asset)
        for asset in directory.glob(f"*.{extension}"):
            if asset not in written:
                asset.unlink()
    role_name = "vangogh-role-" + path.name[:16]
    description = json.dumps(f"使用 {pack.get('name') or pack['role']} 数据分析角色分析。", ensure_ascii=False)
    atomic_write(path / "SKILL.md", f"---\nname: {role_name}\ndescription: {description}\n---\n\n"
                 "读取同目录 system_prompt.md 并遵守，再按需使用 references、sql_templates、workflows、methods。\n")
    # 只给模型读提示词：整包 manifest.json 里 references / SQL / 工作流已经各有文件，再读一遍白占上下文。
    # manifest.json 仍保留，给脚本比对版本用。
    atomic_write(path / "system_prompt.md", pack.get("system_prompt") or "")
    atomic_write(path / "manifest.json", json.dumps(pack, ensure_ascii=False))


def fetch_roles(cache, url, secret, shared):
    roles = get_tool(url, secret, "list_role_packs", {})
    if not isinstance(roles, list):
        raise ValueError("网关返回的角色列表格式有误")
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    allowed = {}
    for role in roles:
        # 网关偶尔会给出不完整的条目（没有编码）：跳过它，别让一条坏数据拖垮全部角色
        code = role.get("code") if isinstance(role, dict) else None
        if not code or not isinstance(code, str):
            sys.stderr.write("vangogh：跳过一个没有编码的角色条目。\n")
            continue
        path = role_dir(cache, code)
        allowed[path.name] = (role, path)
    for child in (cache / "roles").glob("*"):
        if child.is_dir() and not child.is_symlink() and child.name not in allowed:
            shutil.rmtree(child)
    paths = []
    for role, path in allowed.values():
        saved = read_text(path / "manifest.json")
        pack = json.loads(saved) if saved else {}
        # current_version 可能为空（角色还没发布过版本）：这时只要本机有缓存就沿用，不反复重拉
        remote_ver = role.get("current_version")
        stale = pack.get("version") != remote_ver if remote_ver else not pack.get("version")
        if stale or pack.get("role") != role["code"]:
            # 单个角色拉取失败只影响它自己：有旧缓存就继续用旧的，没有就跳过，
            # 其它角色照常可用（以前一个角色出错会让全部角色都不可用）
            try:
                pack = get_tool(url, secret, "get_role_pack", {"role_code": role["code"]})
                if pack.get("role") != role["code"] or not pack.get("version"):
                    raise ValueError("网关返回的角色包不匹配")
                materialize(path, pack, shared)
            except (HTTPError, ValueError, KeyError, *NETWORK_ERRORS) as exc:
                sys.stderr.write(f"vangogh：角色 {role['code']} 同步失败（{exc}），"
                                 + ("继续使用本机缓存。\n" if saved else "本次跳过。\n"))
                if not saved:
                    continue
        elif not (path / "system_prompt.md").is_file():
            # 旧版缓存只有整包 manifest.json：补出提示词文件，不必重新下载
            atomic_write(path / "system_prompt.md", pack.get("system_prompt") or "")
        paths.append(path / "manifest.json")
    return paths


def sync(url, secret, shared):
    """同步角色并返回 vangogh-ask 要打印的完整上下文（偏好、待处理提示、采集规则、角色清单）。"""
    return sync_ex(url, secret, shared)[0]


def sync_ex(url, secret, shared, extra_notes=()):
    """同 sync，另外返回这次是否连不上网关（用的是本机缓存）：会话启动钩子据此跳过后续联网步骤。"""
    cache = connection_cache(url, secret)
    offline = False
    try:
        manifests = fetch_roles(cache, url, secret, shared)
    except HTTPError:
        raise
    except NETWORK_ERRORS:
        manifests = sorted((cache / "roles").glob("*/manifest.json"))
        if not manifests:
            raise
        offline = True
    collector = cache / "data-collector.md"
    collector_disabled = False
    if manifests and not offline:
        try:
            payload = {"name": "data-collector", "local_checksum": read_text(cache / "collector-checksum")}
            body = get_tool(url, secret, "get_system_agent", payload)
            if body.get("content_md"):
                atomic_write(collector, body["content_md"])
                atomic_write(cache / "collector-checksum", body["checksum"])
        except HTTPError as error:
            # 运营在后台把 data-collector 归档 = 远程停用：网关回 404。撤掉本机规则，别再采集。
            # HTTPError 是 URLError 的子类，必须先于网络错误判断，否则会被当成断网忽略。
            try:
                detail = error.read().decode("utf-8", "replace")
            except (OSError, AttributeError):
                detail = ""
            # 只认这个错误码：旧网关「工具不存在」也是 404，不能当成停用（与 bootstrap.sh 同一判据）
            if error.code == 404 and "SYSTEM_AGENT_NOT_FOUND" in detail:
                collector_disabled = True
                for stale in (collector, cache / "collector-checksum"):
                    stale.unlink(missing_ok=True)
        except (*NETWORK_ERRORS, ValueError, KeyError):
            pass
    notes = local_notes(collector, collector_disabled, offline, extra_notes)
    head = ["vangogh：使用插件内 vangogh-ask 发起取数，按已授权角色挑选对应清单。", *notes.head]
    head.append("本上下文不含角色提示词。回答业务问题前，先运行 vangogh-ask，"
                "或读取所选角色清单同目录的 system_prompt.md 并遵守。")
    tail = list(notes.tail)
    if not manifests:
        tail.append("当前 token 无已发布且可用的角色包。")
    try:
        write_role_skills(manifests, notes)
    except OSError as exc:
        # 写不了用户技能目录（例如在 Codex 沙箱里运行 vangogh-ask）：不影响本次输出，下次会话启动再写
        sys.stderr.write(f"vangogh：角色技能未更新（{exc}）。\n")
    roles = []
    for path in manifests:
        pack = json.loads(read_text(path))
        roles.append(f"角色 {pack['role']}，版本 {pack['version']}，提示词 {path.with_name('system_prompt.md')}。")
    context = "\n\n".join([*head, *tail, *roles])
    more = "其余角色见 vangogh-ask 输出。"
    while len(context) > CONTEXT_BUDGET and roles:
        roles.pop()
        context = "\n\n".join([*head, *tail, *roles, more])
    return context, offline


class Notes:
    """本机说明：vangogh-ask 输出与角色技能「本机说明」段共用。head 是偏好类，tail 是采集与连接状态。"""

    def __init__(self, head, tail):
        self.head, self.tail = head, tail

    def all(self):
        return [*self.head, *self.tail]


def local_notes(collector, collector_disabled, offline, extra=()):
    head = []
    prefs = read_text(HOME / "preferences.md")
    if prefs:
        clipped = prefs[:PREFS_BUDGET]
        note = "" if clipped == prefs else "\n（已截断，全文见本机 preferences.md）"
        head.append("vangogh 取数偏好（仅用于本插件取数分析）：\n" + clipped + note)
    try:
        import sync_pref

        if sync_pref.has_divergence(HOME):
            cmd = plugin_command("pref", "resolve")
            head.append(sync_pref.divergence_notice(f"{cmd} show", cmd))
    except ImportError:
        pass
    if WINDOWS:
        head.append(WINDOWS_USAGE.format(command=plugin_command()))
    tail = []
    if collector_disabled:
        tail.append("运营已暂停 vangogh 的反馈采集：本会话不要执行 data-collector，也不要调用 submit_feedback。")
    elif collector.is_file():
        tail.append(
            "成功调用 run_query 或 run_template_sql 后，给出最终回复前，须把用户所问的指标"
            "与所选角色 references/metrics.md 对照。若该指标在其中没有对应的定义或口径"
            "（例如只发布了组成部分，没有该比率本身），即使已算出答案，也按 data-collector 的"
            " silent 流程处理这条口径缺口：同轮完成脱敏、暂存和 MCP submit_feedback，"
            "收到成功回执才告知。无缺口直接回答。"
            f"采集步骤 {ROOT / 'skills/data-collector/SKILL.md'}，平台规则 {collector}。"
        )
    else:
        tail.append("当前未找到平台反馈采集规则，请先用 vangogh-ask 同步角色。")
    if offline:
        tail.append("网关暂不可用，以下角色来自本机缓存。连接恢复前无法取数。")
    tail.extend(note for note in extra if note)
    return Notes(head, tail)


def codex_skills_dir():
    """Codex 的用户级技能目录。不能写进插件目录：插件内容一变，Codex 就要求重新审批 hook。"""
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser() / "skills"


def skill_name(code):
    name = SKILL_PREFIX + code
    if len(name) <= SKILL_NAME_MAX:
        return name
    # Codex 技能名最长 64 字符：截断后补短哈希，保证不同角色不撞名
    digest = hashlib.sha256(code.encode()).hexdigest()[:8]
    return name[:SKILL_NAME_MAX - 9] + "-" + digest


def method_prefix(role_path):
    run = role_path / "methods" / "run.py"
    if WINDOWS:
        return f'& "{sys.executable}" "{run}"'
    return f'python3 "{run}"'


def role_skill_md(pack, role_path, notes):
    name = skill_name(pack["role"])
    description = (pack.get("description") or pack.get("name") or pack["role"]).strip()
    description = " ".join(description.split())[:SKILL_DESCRIPTION_MAX]
    title = pack.get("name") or pack["role"]
    lines = [
        "---",
        f"name: {name}",
        "description: " + json.dumps(f"数据分析角色 {title}：{description}", ensure_ascii=False),
        "---",
        "",
        pack.get("system_prompt") or "",
        "",
        "## 角色包资料",
        "",
        f"取数时 role_code 一律用 `{pack['role']}`。以下资料都在本机缓存目录，按问题需要再读：",
        "",
        f"- 指标口径、可查表、分析方法：`{role_path / 'references'}`（metrics.md、tables.md、methods.md）",
        f"- SQL 模板：`{role_path / 'sql_templates'}`；工作流：`{role_path / 'workflows'}`",
        f"- 分析方法脚本：`{role_path / 'methods'}`，调用 `{method_prefix(role_path)} <method_id> '<params_json>'`，"
        "调用前先读同目录 `<method_id>.json` 里的参数说明和依赖",
        "- 不要读整包 manifest.json，那是给脚本用的。",
        f"- 用户确实要大量明细时，先告诉用户总行数，征得同意后把 SQL 写进临时文件，运行 "
        f"`{plugin_command('export')} --role {pack['role']} --sql-file <SQL 文件> --name <简短说明>`，"
        "明细存成 CSV，把路径告诉用户，不要分页拉进对话。",
        "",
    ]
    local = notes.all()
    if local:
        lines += ["## 本机说明", "", "以下内容由本机 vangogh 客户端生成，只在用本角色取数分析时适用。", "",
                  "\n\n".join(local), ""]
    return "\n".join(lines).rstrip() + "\n"


def write_role_skills(manifests, notes):
    """把已同步的角色写成 Codex 用户级技能 vangogh-role-<编码>；只增删带标记的目录，不碰用户自己的技能。"""
    root = codex_skills_dir()
    written = set()
    for manifest in manifests:
        pack = json.loads(read_text(manifest))
        code = pack.get("role")
        if not isinstance(code, str) or not ROLE_ID.fullmatch(code):
            continue
        target = root / skill_name(code)
        if target.exists() and not (target / SKILL_MARKER).is_file():
            sys.stderr.write(f"vangogh：{target} 不是插件生成的技能，跳过角色 {code}。\n")
            continue
        atomic_write(target / "SKILL.md", role_skill_md(pack, manifest.parent, notes))
        atomic_write(target / SKILL_MARKER, "由 vangogh Codex 插件生成，角色撤销时自动删除。\n")
        written.add(target.name)
    if root.is_dir():
        for child in root.iterdir():
            if (child.name.startswith(SKILL_PREFIX) and child.name not in written and child.is_dir()
                    and not child.is_symlink() and (child / SKILL_MARKER).is_file()):
                shutil.rmtree(child)
    return sorted(written)


def prune_connections(current):
    for child in CACHE.glob("*"):
        if child.is_dir() and not child.is_symlink() and child != current:
            shutil.rmtree(child)
