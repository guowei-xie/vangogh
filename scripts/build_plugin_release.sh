#!/usr/bin/env bash
# 打包客户端插件 / Skill 发布包。
# 用法：
#   ./scripts/build_plugin_release.sh [claude-code|codex|skill-vangogh-operate|all] [版本标签]
#   all = Claude Code 插件 + Codex 插件 + vangogh-operate Skill（两套插件共用 plugins/_shared，必须一起打包）
#   ./scripts/build_plugin_release.sh v1.2.0  # 兼容旧用法：只打 Claude Code 包
set -euo pipefail

export LC_ALL=C
export LANG=C

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# 产物根目录；测试和试构建可用 VANGOGH_RELEASE_OUT_DIR 指到临时目录，避免覆盖本地发布物
OUT_ROOT="${VANGOGH_RELEASE_OUT_DIR:-$REPO_ROOT/static/download}"

TARGET="${1:-claude-code}"
VERSION="${2:-}"
GATEWAY_URL=""

case "$TARGET" in
  codex)
    ;;
  claude-code|skill-vangogh-operate|all)
    ;;
  *)
    VERSION="$TARGET"
    TARGET="claude-code"
    ;;
esac

resolve_gateway_url() {
  python3 - "$REPO_ROOT" <<'PY'
import configparser
import os
import sys
from pathlib import Path


def normalize(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    return url


repo_root = Path(sys.argv[1])
override = normalize(os.environ.get("VANGOGH_RELEASE_GATEWAY_URL", ""))
if override:
    print(override)
    raise SystemExit(0)

env_config = os.environ.get("VANGOGH_CONFIG")
if env_config:
    candidates = [Path(env_config)]
else:
    candidates = [
        repo_root / "deploy/config/config.ini",
        repo_root / "deploy/config/config.dev.ini",
    ]

for path in candidates:
    if not path.exists():
        continue
    parser = configparser.ConfigParser()
    parser.read(path, encoding="utf-8")
    value = normalize(parser.get("server", "gateway_url", fallback=""))
    if value:
        print(value)
        raise SystemExit(0)

searched = ", ".join(str(p) for p in candidates)
print(
    "未配置发布网关地址：请在 VANGOGH_CONFIG 指向的 INI [server] 中设置 gateway_url，"
    "或设置 VANGOGH_RELEASE_GATEWAY_URL。已检查：" + searched,
    file=sys.stderr,
)
raise SystemExit(1)
PY
}

resolve_admin_base_url() {
  # 解析对外 admin REST 基址（写进安装文档的 <admin_base_url>）。
  # 实现挪到 scripts/resolve_admin_base_url.py：这段逻辑出过一次真实事故
  # （config.dev.ini 覆盖 config.ini，发出了运营连不上的 admin 地址），需要单测盯住。
  # 解析失败（如网关是对外地址却解析出 loopback）会返回非零，发布当场失败。
  # $1=已解析的网关地址。
  python3 "$REPO_ROOT/scripts/resolve_admin_base_url.py" "$1" "$REPO_ROOT"
}

subst_placeholders() {
  # 把 staged 文件里的 <gateway_url> / <admin_base_url> 占位符替换为真实值（就地）。
  # $1=文件路径 $2=网关地址 $3=admin 基址
  python3 - "$1" "$2" "$3" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
# .ps1 必须带 UTF-8 BOM：Windows PowerShell 5.1 对无 BOM 的文件按系统代码页（中文系统是 GBK）解析，
# 中文字符串会乱码成语法错误，脚本一行都跑不起来。其余文件（.sh、.md）不能带 BOM。
# utf-8-sig 读时去掉已有的 BOM、写时补上，源码带不带 BOM 结果都一样。
# 纯 ASCII 的 .ps1 不加 BOM：Codex 的一键安装用 `irm | iex` 执行，BOM 会被当成脚本内容导致语法错误。
# newline=""：读写都保留原行尾（.cmd / .ps1 是 CRLF）
with open(path, encoding="utf-8-sig", newline="") as source:
    text = source.read()
text = text.replace("<gateway_url>", sys.argv[2]).replace("<admin_base_url>", sys.argv[3])
encoding = "utf-8-sig" if path.suffix.lower() == ".ps1" and not text.isascii() else "utf-8"
path.write_text(text, encoding=encoding, newline="")
PY
}

json_version() {
  # 读 JSON 文件顶层 version 字段。$1=文件路径
  python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['version'])" "$1"
}

prepare_claude_code_stage() {
  # Claude Code 包的构建期生成物。$1=staging 里的插件目录
  local staged="$1"
  # 1) 描述文件官方位置是 .claude-plugin/plugin.json；根目录放一份同内容副本，
  #    只为线上旧版自更新器 / 安装器的文件检查与读版本（它们只认根目录）。
  cp "$staged/.claude-plugin/plugin.json" "$staged/plugin.json"
  # 2) 反馈采集代理只有一个来源：src/vangogh/admin/templates/data_collector_agent.md
  #    （数据库种子同一份）。包里这份是离线兜底，运行时会被网关下发的版本覆盖。
  mkdir -p "$staged/agents"
  cp "$REPO_ROOT/src/vangogh/admin/templates/data_collector_agent.md" "$staged/agents/data-collector.md"
  # 3) MCP 地址写死成发布网关（桌面 App 不继承 shell 环境，${VAR} 取不到）；token 由 headersHelper 现取。
  python3 - "$staged/.mcp.json" "$GATEWAY_URL" <<'PY'
import json, sys
from pathlib import Path
path, gateway = Path(sys.argv[1]), sys.argv[2]
data = json.loads(path.read_text(encoding="utf-8"))
for server in data.get("mcpServers", {}).values():
    server["url"] = server["url"].replace("${VANGOGH_GATEWAY_URL}", gateway)
    if "headers" in server:
        raise SystemExit("[lint] .mcp.json 不应再带 headers（token 由 headersHelper 现取）")
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
  # 4) 源码树里本地调试生成的角色技能不进包
  rm -rf "$staged"/skills/vangogh-role-*
  echo "已生成 Claude Code 包内的根目录 plugin.json、agents/data-collector.md，并写入 MCP 地址"
}

build_one() {
  local name="$1"
  local src_dir="$2"
  local out_dir="$3"
  local latest_name="$4"
  local version_prefix="$5"
  local plugin_json_rel="${6:-plugin.json}"
  local install_doc_rel="${7:-}"
  # 额外随渠道发布、且需做 <gateway_url> / <admin_base_url> 替换的文件（空格分隔的相对路径）。
  # 目前仅 claude-code 渠道用：桌面安装文档 + macOS/Windows 一键安装器。
  local extra_publish="${8:-}"

  if [[ ! -d "$src_dir" ]]; then
    echo "缺少插件目录：$src_dir" >&2
    exit 1
  fi

  # plugin layout sanity（claude-code 端必须含 .mcp.json，plugin.json 不允许有废弃字段）
  if [[ "$(basename "$src_dir")" == "vangogh" && "$src_dir" == *"/claude-code/"* ]]; then
    if [[ ! -f "$src_dir/.mcp.json" ]]; then
      echo "[lint] 缺少 $src_dir/.mcp.json（Claude Code 注册 MCP server 必须放此文件）" >&2
      exit 1
    fi
    if python3 - "$src_dir/$plugin_json_rel" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
sys.exit(0 if "mcpServerConfig" in d else 1)
PY
    then
      echo "[lint] $src_dir/$plugin_json_rel 残留废弃字段 mcpServerConfig，请删除" >&2
      exit 1
    fi
  fi

  # macOS 自带 bash 3.2 在 UTF-8 locale 下会把 "$VAR（" 里全角字符的首字节吞进变量名：
  # 变量后紧跟中文 / 全角符号必须写成 ${VAR}。发布前拦一道。
  if ! python3 - "$src_dir" "$REPO_ROOT/plugins/_shared" <<'PY'
import re, sys
from pathlib import Path
pat = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7F]")
hits = []
for root in sys.argv[1:]:
    for path in sorted(Path(root).rglob("*.sh")):
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.lstrip().startswith("#") and pat.search(line):
                hits.append(f"{path}:{no}")
if hits:
    print("[lint] 变量后紧跟中文/全角符号，请改成 ${VAR}：\n  " + "\n  ".join(hits), file=sys.stderr)
    sys.exit(1)
PY
  then
    exit 1
  fi

  mkdir -p "$out_dir"
  local latest="$out_dir/$latest_name"
  local stage_root
  stage_root="$(mktemp -d)"
  cp -a "$src_dir" "$stage_root/"
  local staged_dir="$stage_root/$(basename "$src_dir")"

  # 把 plugins/_shared/ 同步进 plugin 包内的 scripts/_shared/，
  # 保证 hook / 命令脚本在解压后的 plugin 目录里能 import 共享模块。
  local shared_src="$REPO_ROOT/plugins/_shared"
  if [[ -d "$shared_src" ]]; then
    # 源码树里可能用相对软链 scripts/_shared -> ../../../_shared 方便本地开发；
    # 在 staging 副本里这条软链会变成悬挂指针，先无脑清掉再实拷贝。
    rm -rf "$staged_dir/scripts/_shared"
    mkdir -p "$staged_dir/scripts/_shared"
    cp -a "$shared_src"/. "$staged_dir/scripts/_shared/"
    echo "已同步 _shared 进 $name: $staged_dir/scripts/_shared/"
  else
    echo "[lint] 缺少 ${shared_src}，插件内脚本将无法 import 共享模块" >&2
    exit 1
  fi

  if [[ "$src_dir" == "$REPO_ROOT/plugins/claude-code/vangogh" ]]; then
    prepare_claude_code_stage "$staged_dir"
  fi

  # 根据 plugin.json + .mcp.json 推导 Claude Code 实际生成的 MCP 工具名前缀，
  # 写入 plugin 包内 _naming.json。后续 doctor 探针可对照"实际 vs 预期"做漂移检测。
  python3 - "$staged_dir" <<'PY'
import json
import pathlib
import sys

staged = pathlib.Path(sys.argv[1])
plugin_json = staged / "plugin.json"
mcp_json = staged / ".mcp.json"

plugin_name = None
if plugin_json.is_file():
    try:
        plugin_name = json.loads(plugin_json.read_text()).get("name")
    except Exception:
        plugin_name = None
plugin_name = plugin_name or staged.name

servers: list[str] = []
if mcp_json.is_file():
    try:
        servers = sorted(json.loads(mcp_json.read_text()).get("mcpServers", {}).keys())
    except Exception:
        servers = []

# 命名规则的唯一事实源在 plugins/_shared/vangogh_mcp_naming.py（识别侧与生成侧同文件）。
# 此刻 _shared 已被上面那段同步进 staging，直接从包内取，别在这儿再抄一份 f-string。
sys.path.insert(0, str(staged / "scripts" / "_shared"))
from vangogh_mcp_naming import build_expected_prefixes  # noqa: E402

prefixes = build_expected_prefixes(plugin_name, servers)

manifest = {
    "schema_version": 1,
    "plugin_name": plugin_name,
    "mcp_servers": servers,
    "expected_prefixes": prefixes,
    "data_tools": ["run_query", "run_template_sql", "describe_table", "list_tables"],
    "note": "Generated by scripts/build_plugin_release.sh. Do not edit by hand.",
}
(staged / "_naming.json").write_text(
    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    encoding="utf-8",
)
print(f"已写入 _naming.json: plugin={plugin_name}, servers={servers}, prefixes={len(prefixes)}")
PY

  if [[ "$src_dir" == "$REPO_ROOT/plugins/codex/vangogh" ]]; then
    cp "$staged_dir/defaults/tool-naming.json" "$staged_dir/_naming.json"
  fi

  # 写 _release.json：把「本包从哪个网关发布、版本号多少、下载目录叫什么」烙进包内。
  # 读它的是运营 skill 的 self_update（没装过客户端插件的机器上靠它找下载地址）和
  # Codex 的 local_config（找网关地址）；Claude Code 客户端的 self_update 不读它。
  # 与 _naming.json 并列，都是构建产物，不手工编辑。
  python3 - "$staged_dir" "$plugin_json_rel" "$GATEWAY_URL" "$(basename "$out_dir")" <<'RELEASE_PY'
import json
import pathlib
import sys

staged, version_rel, gateway_url, download_path = (
    pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
)

version = ""
version_file = staged / version_rel
if version_file.is_file():
    raw = version_file.read_text(encoding="utf-8")
    if version_file.suffix == ".json":
        try:
            version = json.loads(raw).get("version", "") or ""
        except Exception:
            version = ""
    else:
        version = next((line.strip() for line in raw.splitlines() if line.strip()), "")

(staged / "_release.json").write_text(
    json.dumps(
        {
            "schema_version": 1,
            "version": version,
            "gateway_url": gateway_url,
            "download_path": download_path,
            "note": "Generated by scripts/build_plugin_release.sh. Do not edit by hand.",
        },
        ensure_ascii=False,
        indent=2,
    )
    + "\n",
    encoding="utf-8",
)
print(f"已写入 _release.json: version={version}, gateway={gateway_url}, path={download_path}")
RELEASE_PY

  # 发布前一次性解析 admin 基址（install_doc 与 extra_publish 两块共用，避免重复解析 config.ini）。
  local admin_base_url=""
  if [[ ( -n "$install_doc_rel" && -f "$staged_dir/$install_doc_rel" ) || -n "$extra_publish" ]]; then
    admin_base_url="$(resolve_admin_base_url "$GATEWAY_URL")"
  fi

  if [[ -n "$install_doc_rel" && -f "$staged_dir/$install_doc_rel" ]]; then
    subst_placeholders "$staged_dir/$install_doc_rel" "$GATEWAY_URL" "$admin_base_url"
    cp "$staged_dir/$install_doc_rel" "$out_dir/$(basename "$install_doc_rel")"
    echo "已写安装说明：$out_dir/$(basename "$install_doc_rel") (gateway=$GATEWAY_URL, admin=$admin_base_url)"
  fi

  # 额外发布文件：同样替换占位符（替换后既留在 tar 内、也单独拷到下载目录，
  # 便于用户先 curl 安装器再执行）。staging 内替换 → tar 里的安装器也带真实网关地址。
  if [[ -n "$extra_publish" ]]; then
    for rel in $extra_publish; do
      if [[ ! -f "$staged_dir/$rel" ]]; then
        echo "[lint] 缺少待发布文件：$staged_dir/$rel" >&2
        exit 1
      fi
      subst_placeholders "$staged_dir/$rel" "$GATEWAY_URL" "$admin_base_url"
      cp "$staged_dir/$rel" "$out_dir/$(basename "$rel")"
      echo "已发布并替换网关地址：$out_dir/$(basename "$rel") (gateway=$GATEWAY_URL)"
    done
  fi

  tar --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' \
      --exclude='node_modules' \
      -czf "$latest" -C "$stage_root" "$(basename "$src_dir")"
  rm -rf "$stage_root"
  echo "已生成 ${name}：$latest"

  local latest_sha
  latest_sha=$(shasum -a 256 "$latest" | awk '{print $1}')

  if [[ -n "$VERSION" ]]; then
    local versioned="$out_dir/${version_prefix}-${VERSION}.tar.gz"
    cp "$latest" "$versioned"
    echo "已生成 ${name}：$versioned"
  fi

  local version_file="$src_dir/$plugin_json_rel"
  if [[ -r "$version_file" ]]; then
    local ver built_at
    case "$version_file" in
      *.json)
        ver=$(json_version "$version_file" 2>/dev/null || echo "unknown")
        ;;
      *)
        # 纯文本 VERSION 文件：取首行非空内容
        ver=$(awk 'NF{print; exit}' "$version_file" 2>/dev/null || echo "unknown")
        ver="${ver:-unknown}"
        ;;
    esac
    built_at=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
    # 把 latest tar 的 sha256 一起写出，bootstrap 拉取后可校验完整性。
    printf '{"version":"%s","built_at":"%s","sha256":"%s"}\n' \
      "$ver" "$built_at" "$latest_sha" > "$out_dir/plugin-version.json"
    echo "已写版本文件：$out_dir/plugin-version.json ($ver, sha256=${latest_sha:0:12}…)"
  fi
}

if [[ "$TARGET" == "claude-code" || "$TARGET" == "all" ]]; then
  GATEWAY_URL="$(resolve_gateway_url)"
  build_one \
    "Claude Code 插件包" \
    "$REPO_ROOT/plugins/claude-code/vangogh" \
    "$OUT_ROOT/claude-plugin" \
    "vangogh-plugin-latest.tar.gz" \
    "vangogh-plugin" \
    ".claude-plugin/plugin.json" \
    "INSTALL.md" \
    "scripts/install-desktop.sh scripts/install-desktop.ps1"
fi

if [[ "$TARGET" == "skill-vangogh-operate" || "$TARGET" == "all" ]]; then
  if [[ -z "$GATEWAY_URL" ]]; then
    GATEWAY_URL="$(resolve_gateway_url)"
  fi
  build_one \
    "vangogh-operate Skill 包" \
    "$REPO_ROOT/skills/vangogh-operate" \
    "$OUT_ROOT/skill-vangogh-operate" \
    "vangogh-operate-skill-latest.tar.gz" \
    "vangogh-operate-skill" \
    "VERSION" \
    "SKILL_INSTALL.md"
fi

# Codex 走自己的本地 marketplace；all 也会打，避免改了 _shared 只发了一套。
if [[ "$TARGET" == "codex" || "$TARGET" == "all" ]]; then
  if [[ -z "$GATEWAY_URL" ]]; then
    GATEWAY_URL="$(resolve_gateway_url)"
  fi
  build_one \
    "Codex 插件包" \
    "$REPO_ROOT/plugins/codex/vangogh" \
    "$OUT_ROOT/codex-plugin" \
    "vangogh-codex-plugin-latest.tar.gz" \
    "vangogh-codex-plugin" \
    ".codex-plugin/plugin.json" \
    "INSTALL.md" \
    "scripts/install-codex.sh scripts/install-codex.ps1 scripts/codex_setup.py"
fi
