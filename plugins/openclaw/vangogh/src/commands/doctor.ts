import type { OpenClawPluginCliContext } from "../util/cli-types.js";
import { existsSync, statSync } from "node:fs";
import { resolveTokenPath, resolveStateDir, sharedDir, pluginRoot } from "../util/paths.js";
import { runPython } from "../util/spawn-python.js";

type DoctorCheck = { name: string; ok: boolean; detail: string };

export function registerDoctorCommand(ctx: OpenClawPluginCliContext): void {
  ctx.program
    .command("vangogh-doctor")
    .description("检查 vangogh 插件状态：token / gateway / 角色包缓存")
    .action(async () => {
      const entry = ctx.config?.plugins?.entries?.["openclaw-vangogh"] as
        | { config?: Record<string, unknown> }
        | undefined;
      const pluginConfig = (entry?.config ?? {}) as {
        gatewayUrl?: string;
        tokenPath?: string;
        stateDir?: string;
      };
      const tokenPath = resolveTokenPath(pluginConfig.tokenPath);
      const stateDir = resolveStateDir(pluginConfig.stateDir);
      const checks: DoctorCheck[] = [];

      checks.push({
        name: "token",
        ok: existsSync(tokenPath),
        detail: existsSync(tokenPath)
          ? `${tokenPath} 存在（${statSync(tokenPath).size} bytes）`
          : `${tokenPath} 不存在 —— 跑 onboarding 向导写入`,
      });

      checks.push({
        name: "state-dir",
        ok: existsSync(stateDir),
        detail: existsSync(stateDir) ? `${stateDir} 存在` : `${stateDir} 未初始化`,
      });

      checks.push({
        name: "gateway-url",
        ok: Boolean(pluginConfig.gatewayUrl),
        detail: pluginConfig.gatewayUrl
          ? `${pluginConfig.gatewayUrl}`
          : "未配置 plugins.config.openclaw-vangogh.gatewayUrl",
      });

      const mcpEntry = ctx.config?.mcp?.servers?.["vangogh"] as
        | { url?: string }
        | undefined;
      checks.push({
        name: "mcp-config",
        ok: Boolean(mcpEntry?.url),
        detail: mcpEntry?.url
          ? `mcp.servers.vangogh -> ${mcpEntry.url}`
          : "mcp.servers.vangogh 未配置 —— 跑 `openclaw mcp set vangogh '{...}'`",
      });

      const root = pluginRoot(import.meta.url);
      const sync = await runPython(["-m", "sync_pref", "--status"], {
        sharedDir: sharedDir(root),
        timeoutMs: 20_000,
      });
      checks.push({
        name: "prefs-sync",
        ok: sync.exitCode === 0,
        detail: sync.exitCode === 0 ? sync.stdout.trim() : sync.stderr.trim(),
      });

      // eslint-disable-next-line no-console
      console.log("\nvangogh doctor:");
      for (const c of checks) {
        // eslint-disable-next-line no-console
        console.log(`  [${c.ok ? "OK" : "!!"}] ${c.name}: ${c.detail}`);
      }
      const failed = checks.filter((c) => !c.ok).length;
      if (failed > 0) {
        ctx.logger.warn?.(`vangogh-doctor: ${failed} 项检查未通过`);
        process.exitCode = 1;
      }
    });
}
