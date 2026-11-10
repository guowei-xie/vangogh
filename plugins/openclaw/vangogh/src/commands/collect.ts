import type { OpenClawPluginCliContext } from "../util/cli-types.js";

export function registerCollectCommand(ctx: OpenClawPluginCliContext): void {
  ctx.program
    .command("vangogh-collect")
    .description("整理本轮 data-collector 反馈：召唤 vangogh-data-collector skill")
    .option("--dry-run", "只列出候选信号，不向服务端提交")
    .action((opts: { dryRun?: boolean }) => {
      ctx.logger.info?.(
        `[vangogh-collect] 请把控制权交给 vangogh-data-collector skill${opts.dryRun ? "（dry-run）" : ""}`,
      );
      // eslint-disable-next-line no-console
      console.log(
        "\n请在 openclaw agent 会话中召唤 `vangogh-data-collector` skill，",
      );
      // eslint-disable-next-line no-console
      console.log(
        "它会扫描本轮 transcript（MCP 调用 / SQL 错误 / 5xx / 429）并产出 ChangeProposal 候选。",
      );
      if (opts.dryRun) {
        // eslint-disable-next-line no-console
        console.log("传入 --dry-run，data-collector 将只展示候选不提交。");
      }
    });
}
