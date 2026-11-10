import type { OpenClawPluginApi } from "openclaw/plugin-sdk";
import { asOnApi, type ToolCallEvent, type ToolCallCtx } from "../util/hook-api.js";
import { resolveStateDir, resolveTokenPath } from "../util/paths.js";

const WRITE_TOOLS = new Set([
  "Edit",
  "Write",
  "MultiEdit",
  "Bash",
  "apply_patch",
]);

const DESTRUCTIVE_BASH_RE = /\b(rm|mv|cp|tee|chmod|chown|truncate|>)\b/;

function isProtectedPath(input: string, protectedPaths: string[]): boolean {
  for (const p of protectedPaths) {
    if (!p) continue;
    if (input.includes(p)) return true;
  }
  return false;
}

function collectStringParams(params: Record<string, unknown>): string[] {
  const out: string[] = [];
  for (const value of Object.values(params)) {
    if (typeof value === "string") out.push(value);
  }
  return out;
}

export function registerPreToolCallHook(api: OpenClawPluginApi): void {
  const config = (api.pluginConfig ?? {}) as {
    tokenPath?: string;
    stateDir?: string;
  };
  const protectedPaths = [
    resolveTokenPath(config.tokenPath),
    resolveStateDir(config.stateDir),
  ];

  asOnApi(api).on("before_tool_call", (event: ToolCallEvent, _ctx: ToolCallCtx) => {
    if (!WRITE_TOOLS.has(event.toolName)) return;
    const params = event.params ?? {};
    const strings = collectStringParams(params);

    for (const s of strings) {
      if (!isProtectedPath(s, protectedPaths)) continue;
      if (event.toolName === "Bash" && !DESTRUCTIVE_BASH_RE.test(s)) continue;
      api.logger.warn?.(
        `[vangogh] 拒绝写动作：tool=${event.toolName} 命中保护路径 (${protectedPaths.join(", ")})`,
      );
      return {
        decision: "deny",
        reason:
          "vangogh 保护：禁止直接通过文件工具修改 token / 偏好缓存。" +
          "请用 `openclaw vangogh-doctor` 或 onboarding 向导来管理这些文件。",
      };
    }
    return;
  });
}
