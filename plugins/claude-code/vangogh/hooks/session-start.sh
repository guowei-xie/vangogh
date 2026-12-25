#!/usr/bin/env bash
# SessionStart hook：调用 bootstrap.sh 同步缓存 → 从缓存生成插件目录里的角色技能
# （skills/vangogh-role-<编码>/，scripts/role_skills.py）+ plugin 自带 agents/data-collector.md
# （覆盖式更新到网关最新版本）→ 注入一句常驻说明。不往项目目录写任何文件。
#
# 注入只有一句「有这个插件、要取数时先加载角色技能」：多数会话与取数无关，偏好、导出命令、
# 各类待处理提示都写进角色技能 SKILL.md 末尾的「本机说明」段，用到角色时模型才会读到。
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

# 触发来源（stdin JSON 的 source：startup / resume / clear / compact / fork）。
# 只有新开（startup / resume / fork）才做自更新、同步缓存与偏好、重写角色技能；clear / compact
# 只重新注入那一句，不联网也不写盘。读不到 stdin 时按新开处理。
HOOK_SOURCE="startup"
if [[ ! -t 0 ]]; then
  _hook_input=$(cat 2>/dev/null || true)
  if [[ "$_hook_input" =~ \"source\"[[:space:]]*:[[:space:]]*\"([a-z]+)\" ]]; then
    HOOK_SOURCE="${BASH_REMATCH[1]}"
  fi
fi
FULL_SYNC=1
case "$HOOK_SOURCE" in clear|compact) FULL_SYNC=0 ;; esac

emit()  { printf '%s\n' "$1" >&2; }
inject() { printf '<additional-system-instructions>%s</additional-system-instructions>' "$1"; }

mkdir -p "$VANGOGH_HOME/cache" "$PLUGIN_DIR/agents"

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

# 常驻的那一句。变量后面紧跟全角字符时一律写成 ${VAR}：macOS 自带 bash 3.2 会把全角首字节吞进变量名。
ONLY_WHEN_USED="仅当用户要用 vangogh 取数时再告知，其余任务不要提。"
RESIDENT="本机装有 vangogh 插件（团队业务数据取数）。仅当用户要查业务数据时使用：先用 Skill 工具加载对应的 vangogh 角色技能（如 \`Skill(vangogh:<角色编码>)\`），再调用它的 MCP 工具。技能列表里没有某个角色时，直接读 \`${PLUGIN_DIR}/skills/vangogh-role-<角色编码>/SKILL.md\`。其余任务忽略本插件。"

if [[ -z "$TOKEN" ]]; then
  inject "vangogh 插件已安装但还没配置 token：需要运行 /vangogh:token-set <token>，然后 bash ~/.vangogh/plugin/scripts/bootstrap.sh。${ONLY_WHEN_USED}"
  exit 0
fi

# 插件自更新的「生效」步骤：bootstrap 发现新版只下载校验（--prepare），在下一次新开会话的这里换上。
# 不在会话进行中换包，也不提示用户重启。放在 bootstrap 之前；没有待生效包时是纯 no-op。
# 只重定向 stdout —— 本 hook 的 stdout 是 additional-system-instructions 注入通道。
(( FULL_SYNC )) && for _su in "$PLUGIN_DIR/scripts/_shared/self_update.py" \
           "$PLUGIN_DIR/../../_shared/self_update.py"; do
  if [[ -f "$_su" ]]; then
    "$PYBIN" "$_su" --apply-if-ready --kind claude --plugin-dir "$PLUGIN_DIR" >/dev/null || true
    break
  fi
done

# bootstrap 失败不阻断 hook：仍尝试用现有缓存派生 project 文件。
BOOTSTRAP_SCRIPT="$PLUGIN_DIR/scripts/bootstrap.sh"
if (( ! FULL_SYNC )); then
  :  # clear / compact：沿用已有缓存，只重新注入
elif [[ -f "$BOOTSTRAP_SCRIPT" ]]; then
  bash "$BOOTSTRAP_SCRIPT"
  bootstrap_rc=$?
  if [[ "$bootstrap_rc" -eq 2 ]]; then
    emit "[vangogh] bootstrap 报告部分角色拉取失败，使用本地缓存继续"
  fi
else
  emit "[vangogh] 未找到 bootstrap.sh ($BOOTSTRAP_SCRIPT)，跳过缓存同步"
fi

# 旧版免确认放行的是整个 server（还捎带了全局同名 server）；发现这两条旧规则时换成
# 逐个只读工具。旧写法的 Skill(<角色>) / 相对路径分析脚本条目跟着改名（范围不变）。
# 只收窄或等价改名、写前备份；先 grep 一下，绝大多数会话不必起 Python。
# 放在 bootstrap 之后：改名要靠缓存认出哪些 Skill(<编码>) 是我们下发的角色。
CC_SETTINGS="${CLAUDE_CONFIG_DIR:-${HOME}/.claude}/settings.json"
if (( FULL_SYNC )) && [[ -r "$CC_SETTINGS" ]] \
   && grep -Eq '"mcp__(plugin_vangogh_)?vangogh"|methods/run\.py:\*\)"' "$CC_SETTINGS" 2>/dev/null; then
  "$PYBIN" "$PLUGIN_DIR/scripts/render_mcp_config.py" --target narrow-permissions \
    --plugin-dir "$PLUGIN_DIR" --settings-path "$CC_SETTINGS" >&2 || true
fi

# 共享目录：构建时同步到 <plugin>/scripts/_shared/，dev 仓库直接读 plugins/_shared/
SHARED_DIR=""
for cand in "$PLUGIN_DIR/scripts/_shared" "$PLUGIN_DIR/../../_shared"; do
  if [[ -f "$cand/materialize_methods.py" ]]; then
    SHARED_DIR="$cand"
    break
  fi
done

shopt -s nullglob
cache_files=("$VANGOGH_HOME/cache/"*.json)
shopt -u nullglob
GW_STATUS=$(cat "$VANGOGH_HOME/cache/gateway-status" 2>/dev/null || echo "")
case "$GW_STATUS" in
  auth)         GW_HINT="token 无效、已过期或被停用：请联系管理员重置，再运行 /vangogh:token-set <token>。" ;;
  rate_limited) GW_HINT="网关暂时限流：稍等片刻后新开会话即可。" ;;
  network)      GW_HINT="连不上网关：请检查网络 / VPN；仍不行运行 /vangogh:doctor。" ;;
  http_*)       GW_HINT="网关返回错误（${GW_STATUS#http_}）：请运行 /vangogh:doctor，或联系运营。" ;;
  *)            GW_HINT="" ;;
esac
if (( ${#cache_files[@]} == 0 )); then
  # 角色全部下线：插件目录里生成过的角色技能一并撤掉（只删带生成标记的）
  (( FULL_SYNC )) && [[ -n "$SHARED_DIR" ]] && "$PYBIN" "$PLUGIN_DIR/scripts/role_skills.py" "$VANGOGH_HOME/cache" "$PLUGIN_DIR" "$SHARED_DIR" >/dev/null 2>&1
  inject "vangogh 插件当前没有可用角色。${GW_HINT:-请运行 /vangogh:doctor 检查，或联系运营确认 token 已授权角色。}${ONLY_WHEN_USED}"
  exit 0
fi

# clear / compact：同一个会话里的重注入，角色技能和代理文件在新开时已经写好，这里不再写盘。
if (( ! FULL_SYNC )); then
  inject "$RESIDENT"
  exit 0
fi
export VANGOGH_GW_HINT="$GW_HINT"
export VANGOGH_RESIDENT="$RESIDENT"
export VANGOGH_ONLY_WHEN_USED="$ONLY_WHEN_USED"

DC_CACHE_MD="$VANGOGH_HOME/cache/system-agent-data-collector.md"
# data-collector 必须放 plugin 自带 agents/ 目录，Claude Code 在 session 启动时按
# `<plugin>:<agent_name>` 注册子代理；放到 PROJECT_DIR/.claude/agents/ 不会被注册。
# 网关下发的新版本写入这里，下一次 session 启动时由 Claude Code 重新读取。
# 运营停用（bootstrap 留下 data-collector.disabled）时撤掉代理文件，角色技能里也告诉模型别采集。
DC_AGENT_MD="$PLUGIN_DIR/agents/data-collector.md"
DC_DISABLED=0
if [[ -e "$VANGOGH_HOME/cache/data-collector.disabled" ]]; then
  DC_DISABLED=1
  rm -f "$DC_AGENT_MD" 2>/dev/null || true
elif [[ -r "$DC_CACHE_MD" ]]; then
  cp "$DC_CACHE_MD" "$DC_AGENT_MD" 2>/dev/null || emit "[vangogh] 警告：无法写入 ${DC_AGENT_MD}（plugin 目录只读？）"
fi
# 代理正文由网关下发，不知道插件装在哪：在尾部追加本机命令的绝对路径（与免确认清单逐字一致）。
if (( ! DC_DISABLED )) && [[ -f "$DC_AGENT_MD" ]]; then
  "$PYBIN" "$PLUGIN_DIR/scripts/dc_overlay.py" "$DC_AGENT_MD" "$PLUGIN_DIR" || true
fi
export VANGOGH_DC_DISABLED="$DC_DISABLED"
export VANGOGH_HOOK_SOURCE="$HOOK_SOURCE"

# 最后一道兜底：下面这段不管因为什么失败，都留一句说明并正常退出，不让会话毫无提示。
"$PYBIN" - <<'PY' "$VANGOGH_HOME/cache" "$PLUGIN_DIR" "$VANGOGH_HOME/preferences.md" "$DC_AGENT_MD" "$SHARED_DIR" "$PYBIN" "$PROJECT_DIR" || printf '%s' "<additional-system-instructions>vangogh 插件本次没能加载角色说明：需要运行 /vangogh:doctor 自检，仍不行就重新安装插件。${ONLY_WHEN_USED}</additional-system-instructions>"
import os, sys
from pathlib import Path

cache_dir, plugin_dir, prefs_file, dc_agent_md, shared_dir = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
pybin = sys.argv[6] if len(sys.argv) > 6 and sys.argv[6] else "python3"
project_dir = sys.argv[7] if len(sys.argv) > 7 else ""
vangogh_home = Path(cache_dir).parent
only_when_used = os.environ.get("VANGOGH_ONLY_WHEN_USED", "")

sys.path.insert(0, os.path.join(plugin_dir, "scripts"))
if shared_dir:
    sys.path.insert(0, shared_dir)
def degraded(reason):
    """插件文件不全或缓存损坏时的降级注入：至少让模型知道有哪些角色、该让用户怎么修。"""
    import glob, json
    codes = []
    for fname in sorted(glob.glob(os.path.join(cache_dir, "*.json"))):
        try:
            with open(fname, encoding="utf-8") as handle:
                role = (json.load(handle) or {}).get("role")
        except Exception:  # noqa: BLE001
            continue
        if isinstance(role, str) and role:
            codes.append(role)
    sys.stderr.write(f"[vangogh] 角色说明加载失败，已降级：{reason}\n")
    text = "vangogh 插件本次没能加载角色说明（插件文件不完整或本地数据损坏）。"
    if codes:
        text += "本机缓存的角色编码：" + "、".join(codes) + "。"
    text += "需要运行 /vangogh:doctor 自检，仍不行就重新安装插件。" + only_when_used
    print(f"<additional-system-instructions>{text}</additional-system-instructions>", end="")
    sys.exit(0)

def clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"

# ---- 写进角色技能「本机说明」段的内容 -------------------------------------------
# 这些只在用到角色时才需要：取数偏好 → 导出命令 → 待处理提示（连接问题、反馈采集停用、
# 非换包类的更新告知、偏好待合并、偏好梳理提醒）。它们以前都在会话启动注入里，
# 每个会话都占上下文，其中几条还会让模型在与取数无关的会话里先去处理插件的事。
try:
    from sync_pref import PREF_MAX_CHARS  # type: ignore  # 客户端侧上限的唯一出处
except Exception:  # noqa: BLE001 - _shared 缺失时也要能跑完
    PREF_MAX_CHARS = 1000

prefs = ""
try:
    if os.path.isfile(prefs_file):
        # 偏好文件可能被别的编码存过：坏字节替换掉，不能因此丢掉整段说明。
        with open(prefs_file, encoding="utf-8", errors="replace") as handle:
            prefs = handle.read().strip()
        if "�" in prefs:
            sys.stderr.write("[vangogh] 偏好文件里有无法识别的字符（不是 UTF-8），已替换后加载\n")
except OSError as exc:
    sys.stderr.write(f"[vangogh] 读偏好文件失败：{exc}\n")
# 模板里的「- 例：…」是填写示范，不是用户的偏好：连同 data-collector 的追加标记一起剔掉。
# 用户关掉个人偏好时整段不写（文件原样保留）。
# 清洗规则只在 sync_pref 一处；它加载不了（_shared 缺失）就不写偏好，和下面的分歧提示、梳理提醒一样整段跳过。
prefs_on = False
try:
    import sync_pref  # type: ignore
    prefs_on = sync_pref.prefs_enabled(Path(prefs_file).parent)
    prefs = sync_pref.injectable(prefs) if prefs_on else ""
except Exception as exc:  # noqa: BLE001
    sys.stderr.write(f"[vangogh] 个人偏好未加载：{type(exc).__name__}: {exc}\n")
    prefs = ""
if prefs and len(prefs) > PREF_MAX_CHARS:
    prefs = prefs[:PREF_MAX_CHARS] + "\n（偏好过长已截断，全文见 ~/.vangogh/preferences.md，请提醒用户精简）"

# 插件自更新留下的告知，一次性消费（读完即删）。
# 首行是 [applied] 的是「新版已换上」：换包只发生在新开会话的启动阶段，不提示、不要求重启，
# 读到就丢。其余告知（例如回滚）写进角色技能，用到插件时在回复结尾提一句。
notice = ""
notice_path = os.path.join(cache_dir, "update-notice.txt")
if os.path.isfile(notice_path):
    try:
        with open(notice_path, encoding="utf-8") as handle:
            notice = handle.read().strip()
        os.remove(notice_path)
        if notice.startswith("[applied]"):
            notice = ""
    except Exception:
        notice = ""

divergence = ""
if prefs_on:
    try:
        home = Path(prefs_file).parent
        if sync_pref.has_divergence(home):
            cmd = '"%s" "%s"' % (pybin, Path(shared_dir) / "sync_pref.py")
            divergence = sync_pref.divergence_notice(f"{cmd} diff", f"{cmd} resolve")
    except Exception:
        divergence = ""

# 偏好梳理提醒（没设置过 / 快到字数上限 / 自动记录攒多了），7 天内只提一次。
# 只在新开会话时算：恢复旧会话不提、不消耗节流；有连接问题或分歧待合并时先让用户处理那些。
tune_reminder = ""
gw_hint = os.environ.get("VANGOGH_GW_HINT", "")
if prefs_on and not divergence and not gw_hint \
        and os.environ.get("VANGOGH_HOOK_SOURCE", "startup") == "startup":
    try:
        import pref_tune  # type: ignore
        tune_reminder = pref_tune.reminder_text(Path(prefs_file).parent, consume=True)
    except Exception:  # noqa: BLE001 - 提醒可有可无，不能挡住后面的步骤
        tune_reminder = ""

def demote(text, levels):
    """把一段 Markdown 的标题降几级：这些内容嵌在 SKILL.md 的「## 本机说明」下面，不能再出现同级标题。"""
    import re
    return re.sub(r"(?m)^(#{1,5})(?= )", lambda m: "#" * min(6, len(m.group(1)) + levels), text)

def local_context(export_cmd):
    parts = []
    if prefs:
        parts.append("### vangogh 取数偏好（仅用于本插件取数分析）\n" + demote(prefs, 2))
    parts.append(
        "### 导出大量明细\n"
        "用户确实要大量明细（取数结果被截断）时，先说明总行数，征得同意后运行 "
        f"`{export_cmd} --role <角色编码> --sql-file - --name <简短说明> <<'SQL'`"
        "，SQL 写在下一行起，以单独一行 `SQL` 结束（从标准输入传 SQL，不要另写临时文件）"
        "：明细存成当前目录 vangogh-exports/ 下的 CSV，只返回摘要，回复里给出它打印的文件绝对路径；"
        "需要分析时用 Python 读文件，不要把全量读进对话。"
    )
    if gw_hint:
        parts.append("### 连接问题\n" + gw_hint + "\n本角色的内容来自本机缓存，修好之前取数会失败；取数失败时按此告知用户。")
    if os.environ.get("VANGOGH_DC_DISABLED") == "1":
        parts.append("### 反馈采集已停用\n运营已暂停 vangogh 的反馈采集：本会话不要启动 data-collector，也不要调用 submit_feedback。")
    if notice:
        parts.append("### 客户端更新\n" + clip(notice, 300) + "\n回答完本轮问题后，在回复结尾用一句话把这件事告诉用户。")
    if divergence:
        parts.append(demote(divergence, 1))
    if tune_reminder:
        parts.append(demote(tune_reminder, 1))
    return "\n\n".join(parts)

try:
    from role_skills import export_command, known_roles, sync_role_skills  # noqa: E402

    # 角色技能写进插件目录（skills/vangogh-role-<编码>/），按缓存全量同步，下线的当场删
    packs = sync_role_skills(Path(cache_dir), Path(plugin_dir), shared_dir,
                             local_context(export_command(Path(plugin_dir))))
except Exception as exc:  # noqa: BLE001 - 任何一步坏了都要留下降级注入
    degraded(f"{type(exc).__name__}: {exc}")
if not packs:
    print(f"<additional-system-instructions>vangogh 插件当前没有可用角色包，需要检查网络或联系运营。{only_when_used}</additional-system-instructions>", end="")
    sys.exit(0)

# 旧版散落在项目里的角色技能 / 旧代理文件挪进回收目录；settings.json 里的旧 token 清一次
cleanup_note = ""
try:
    from legacy_cleanup import run as legacy_cleanup  # noqa: E402

    if project_dir:
        cleanup_note = legacy_cleanup(
            Path(project_dir), vangogh_home, Path(plugin_dir),
            Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json",
            known_roles(vangogh_home) | {p["role"] for p in packs},
        )
except Exception as exc:  # noqa: BLE001 - 清理失败不能挡住会话
    sys.stderr.write(f"[vangogh] 旧副本清理失败：{exc}\n")

# ---- 注入给模型的内容 ----------------------------------------------------------
# 只有常驻的那一句（tests/unit/test_session_start_injection.py 卡住长度）。
# 唯一的例外是旧版文件清理：一次性，而且动了用户项目里的文件，必须当轮告知。
parts = [os.environ.get("VANGOGH_RESIDENT", "")]
if cleanup_note:
    parts.append("## vangogh 旧版文件清理\n" + clip(cleanup_note, 600) + "\n请在本轮回复的开头用一句话告诉用户。")
payload = "\n\n".join(p for p in parts if p)
print(f"<additional-system-instructions>{payload}</additional-system-instructions>", end="")

loaded = [p["role"] for p in packs]
summary = f"[vangogh] 已加载 {len(loaded)} 个角色：{', '.join(loaded)}"
if os.path.isfile(dc_agent_md):
    summary += " + data-collector"
sys.stderr.write(summary + "\n")
PY
