import type { OpenClawPluginApi } from "openclaw/plugin-sdk";

/**
 * `api.on(...)` 是 openclaw 运行时实际提供的 hook 注册入口，
 * 但当前公开类型（`OpenClawPluginApi`）未声明该方法 —— 仅声明了
 * `api.registerHook`（签名不同：单参 `InternalHookEvent` handler）。
 *
 * 官方 `@larksuite/openclaw-lark@2026.5.7` 也是直接调 `api.on(event, (event, ctx) => ...)`，
 * 这是事实标准。这里用一个明确的 type extension 包装，避免把 `as any` 散落各处。
 *
 * 一旦官方公开类型补齐 `on`，可以删掉这个 helper。
 */

export type ToolCallEvent = {
  toolName: string;
  params: Record<string, unknown>;
  toolCallId?: string;
  runId?: string;
  result?: unknown;
  error?: unknown;
  durationMs?: number;
};

export type ToolCallCtx = {
  sessionKey?: string;
  toolCallId?: string;
  runId?: string;
};

export type ToolCallHandler = (
  event: ToolCallEvent,
  ctx: ToolCallCtx,
) => void | { decision?: "deny"; reason?: string } | Promise<void | { decision?: "deny"; reason?: string }>;

type OnApi = {
  on(event: "before_tool_call" | "after_tool_call", handler: ToolCallHandler): void;
};

export function asOnApi(api: OpenClawPluginApi): OnApi {
  return api as unknown as OnApi;
}
