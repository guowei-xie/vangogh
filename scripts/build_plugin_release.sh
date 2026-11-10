#!/usr/bin/env bash
# 打包客户端插件 / Skill 发布包。
# 用法：
#   ./scripts/build_plugin_release.sh [claude-code|codex|openclaw|skill-vangogh-operate|all] [版本标签]
#   ./scripts/build_plugin_release.sh v1.2.0  # 兼容旧用法：只打 Claude Code 包
set -euo pipefail

export LC_ALL=C
export LANG=C

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

TARGET="${1:-claude-code}"
VERSION="${2:-}"
GATEWAY_URL=""

case "$TARGET" in
  claude-code|codex|openclaw|skill-vangogh-operate|all)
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
text = path.read_text(encoding="utf-8")
text = text.replace("<gateway_url>", sys.argv[2]).replace("<admin_base_url>", sys.argv[3])
path.write_text(text, encoding="utf-8")
PY
}

json_version() {
  # 读 JSON 文件顶层 version 字段。$1=文件路径
  python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['version'])" "$1"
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

  # Codex Desktop 当前 manifest 校验不接受顶层 hooks 字段；bundled hooks 走
  # plugin 根目录 hooks.json 自动发现。这里仅校验 Codex 端，避免影响其它端插件形态。
  if [[ "$(basename "$src_dir")" == "vangogh" && "$src_dir" == *"/codex/"* ]]; then
    python3 - "$src_dir" "$plugin_json_rel" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
plugin_json = root / sys.argv[2]
data = json.loads(plugin_json.read_text(encoding="utf-8"))
errors = []
if "hooks" in data:
    errors.append(f"{plugin_json} 顶层 hooks 字段不被当前 Codex manifest 校验接受")
for rel in (
    ".mcp.json",
    "hooks.json",
    "skills/ask/SKILL.md",
    "skills/collect/SKILL.md",
    "skills/doctor/SKILL.md",
):
    if not (root / rel).is_file():
        errors.append(f"Codex 插件缺少必要文件：{root / rel}")
if errors:
    for error in errors:
        print(f"[lint] {error}", file=sys.stderr)
    raise SystemExit(1)
PY
  fi

  mkdir -p "$out_dir"
  local latest="$out_dir/$latest_name"
  local stage_root
  stage_root="$(mktemp -d)"
  cp -a "$src_dir" "$stage_root/"
  local staged_dir="$stage_root/$(basename "$src_dir")"

  # 把 plugins/_shared/ 同步进 plugin 包内的 scripts/_shared/，
  # 保证 detect / scorer 在解压后的 plugin 目录里能找到 vangogh_mcp_naming 模块。
  # 详见 plugins/_shared/vangogh_mcp_naming.py 顶部注释。
  local shared_src="$REPO_ROOT/plugins/_shared"
  if [[ -d "$shared_src" ]]; then
    # 源码树里可能用相对软链 scripts/_shared -> ../../../_shared 方便本地开发；
    # 在 staging 副本里这条软链会变成悬挂指针，先无脑清掉再实拷贝。
    rm -rf "$staged_dir/scripts/_shared"
    mkdir -p "$staged_dir/scripts/_shared"
    cp -a "$shared_src"/. "$staged_dir/scripts/_shared/"
    echo "已同步 _shared 进 $name: $staged_dir/scripts/_shared/"
  else
    echo "[lint] 缺少 $shared_src，detect/scorer 将无法 import vangogh_mcp_naming" >&2
    exit 1
  fi

  # 根据 plugin.json + .mcp.json 推导 Claude Code 实际生成的 MCP 工具名前缀，
  # 写入 plugin 包内 _naming.json。后续 doctor 探针可对照"实际 vs 预期"做漂移检测。
  # openclaw 端：plugin.json -> openclaw.plugin.json，且 MCP server 由用户侧 `openclaw mcp set vangogh` 注入，
  # 这里固定使用 "vangogh" 作为 server key，与 onboarding 向导写入用户 openclaw.json 的 key 一致。
  python3 - "$staged_dir" <<'PY'
import json
import pathlib
import sys

staged = pathlib.Path(sys.argv[1])
plugin_json = staged / "plugin.json"
openclaw_plugin_json = staged / "openclaw.plugin.json"
codex_plugin_json = staged / ".codex-plugin" / "plugin.json"
mcp_json = staged / ".mcp.json"

plugin_name = None
for candidate in (plugin_json, openclaw_plugin_json, codex_plugin_json):
    if candidate.is_file():
        try:
            data = json.loads(candidate.read_text())
            plugin_name = data.get("name") or data.get("id")
            if plugin_name:
                break
        except Exception:
            continue
plugin_name = plugin_name or staged.name

servers: list[str] = []
if mcp_json.is_file():
    try:
        servers = sorted(json.loads(mcp_json.read_text()).get("mcpServers", {}).keys())
    except Exception:
        servers = []
# openclaw 端没有 .mcp.json；user 侧由 onboarding 向导写入 mcp.servers.vangogh
if not servers and openclaw_plugin_json.is_file():
    servers = ["vangogh"]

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

  # 写 _release.json：把「本包从哪个网关发布、版本号多少、下载目录叫什么」烙进包内，
  # 供 self_update 在**没有 ~/.vangogh/env 的机器**上解析下载地址——典型场景是只装了
  # 运营 skill vangogh-operate、从未装过客户端插件的运营同学。与 _naming.json 并列，
  # 都是构建产物，不手工编辑。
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
    "$REPO_ROOT/static/download/claude-plugin" \
    "vangogh-plugin-latest.tar.gz" \
    "vangogh-plugin" \
    "plugin.json" \
    "INSTALL.md" \
    "scripts/install-desktop.sh scripts/install-desktop.ps1"
fi

if [[ "$TARGET" == "codex" || "$TARGET" == "all" ]]; then
  if [[ -z "$GATEWAY_URL" ]]; then
    GATEWAY_URL="$(resolve_gateway_url)"
  fi
  build_one \
    "Codex 插件包" \
    "$REPO_ROOT/plugins/codex/vangogh" \
    "$REPO_ROOT/static/download/codex-plugin" \
    "vangogh-codex-plugin-latest.tar.gz" \
    "vangogh-codex-plugin" \
    ".codex-plugin/plugin.json" \
    "CODEX_INSTALL.md"
fi

if [[ "$TARGET" == "openclaw" || "$TARGET" == "all" ]]; then
  if [[ -z "$GATEWAY_URL" ]]; then
    GATEWAY_URL="$(resolve_gateway_url)"
  fi
  openclaw_src="$REPO_ROOT/plugins/openclaw/vangogh"
  if [[ ! -d "$openclaw_src" ]]; then
    echo "缺少 openclaw 插件目录：$openclaw_src" >&2
    exit 1
  fi
  # 版本号有两个落点：pnpm build 用 package.json，发布清单读 openclaw.plugin.json。
  # 不一致会导致产物与 plugin-version.json 对不上，这里强制校验。
  pkg_ver=$(json_version "$openclaw_src/package.json")
  plugin_ver=$(json_version "$openclaw_src/openclaw.plugin.json")
  if [[ "$pkg_ver" != "$plugin_ver" ]]; then
    echo "[openclaw] 版本号不一致：package.json=$pkg_ver / openclaw.plugin.json=$plugin_ver，先同步再打包" >&2
    exit 1
  fi
  # openclaw 插件是 TS 源码，必须先编译出 dist/index.mjs 再打包
  if ! command -v pnpm >/dev/null 2>&1; then
    echo "[openclaw] 需要 pnpm（^10.x）才能构建：https://pnpm.io/installation" >&2
    exit 1
  fi
  echo "[openclaw] 编译 TS → dist/ ..."
  ( cd "$openclaw_src" && pnpm install --frozen-lockfile 2>/dev/null || pnpm install ) >&2
  ( cd "$openclaw_src" && pnpm build ) >&2
  if [[ ! -f "$openclaw_src/dist/index.mjs" ]]; then
    echo "[openclaw] pnpm build 未产出 dist/index.mjs" >&2
    exit 1
  fi
  build_one \
    "OpenClaw 插件包" \
    "$openclaw_src" \
    "$REPO_ROOT/static/download/openclaw-plugin" \
    "vangogh-openclaw-plugin-latest.tar.gz" \
    "vangogh-openclaw-plugin" \
    "openclaw.plugin.json" \
    "OPENCLAW_INSTALL.md"
fi

if [[ "$TARGET" == "skill-vangogh-operate" || "$TARGET" == "all" ]]; then
  if [[ -z "$GATEWAY_URL" ]]; then
    GATEWAY_URL="$(resolve_gateway_url)"
  fi
  build_one \
    "vangogh-operate Skill 包" \
    "$REPO_ROOT/skills/vangogh-operate" \
    "$REPO_ROOT/static/download/skill-vangogh-operate" \
    "vangogh-operate-skill-latest.tar.gz" \
    "vangogh-operate-skill" \
    "VERSION" \
    "SKILL_INSTALL.md"
fi
