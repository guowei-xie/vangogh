import type { OpenClawPluginCliContext } from "../util/cli-types.js";
import { runPython } from "../util/spawn-python.js";
import { sharedDir, pluginRoot } from "../util/paths.js";

export function registerAskCommand(ctx: OpenClawPluginCliContext): void {
  ctx.program
    .command("vangogh-ask")
    .description("调用 vangogh 角色包做业务分析（自动刷新角色缓存后转交 agent）")
    .option("--roles <list>", "限定可用角色，逗号分隔；默认使用 token 绑定的全部角色")
    .argument("<question...>", "业务问题原文")
    .action(async (question: string[], opts: { roles?: string }) => {
      const root = pluginRoot(import.meta.url);
      const shared = sharedDir(root);
      ctx.logger.info?.("[vangogh-ask] 先刷新角色缓存…");
      const materialize = await runPython(
        ["-m", "materialize_methods", "--ensure-fresh"],
        { sharedDir: shared, timeoutMs: 60_000 },
      );
      if (materialize.exitCode !== 0) {
        ctx.logger.error?.(
          `[vangogh-ask] 角色缓存刷新失败 (exit=${materialize.exitCode})：\n${materialize.stderr}`,
        );
        ctx.logger.warn?.("继续尝试基于现有缓存提问；如果失败请先 vangogh-doctor。");
      }
      const rolesNote = opts.roles ? `（限定角色：${opts.roles}）` : "";
      const text = question.join(" ");
      // eslint-disable-next-line no-console
      console.log(
        `\n[vangogh] 请把以下问题转给 vangogh-ask skill 处理${rolesNote}：\n${text}\n`,
      );
      // eslint-disable-next-line no-console
      console.log("（在 openclaw agent 会话中此命令会被自动路由到 vangogh-ask agent skill。）");
    });
}
