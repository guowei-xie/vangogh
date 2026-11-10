import type { OpenClawPluginApi } from "openclaw/plugin-sdk";
import { registerPreToolCallHook } from "./pre-tool-call.js";

export function registerHooks(api: OpenClawPluginApi): void {
  registerPreToolCallHook(api);
}
