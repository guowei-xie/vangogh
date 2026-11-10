import type { OpenClawConfig, PluginLogger } from "openclaw/plugin-sdk";

/**
 * `OpenClawPluginCliContext` 在公开 plugin-sdk 入口中没被 re-export
 * （只在内部 `dist/plugin-sdk/src/plugins/types.d.ts` 里声明），
 * 这里按官方类型形状定义一个最小子集，避免外部依赖深路径。
 *
 * `program` 是 commander 风格 `Command` 实例的子集；只列我们用到的方法。
 */

export type Command = {
  command(name: string): Command;
  description(text: string): Command;
  option(flag: string, description: string, defaultValue?: unknown): Command;
  argument(name: string, description?: string): Command;
  action(handler: (...args: any[]) => unknown | Promise<unknown>): Command;
};

export type OpenClawPluginCliContext = {
  program: Command;
  config: OpenClawConfig;
  workspaceDir?: string;
  logger: PluginLogger;
};
