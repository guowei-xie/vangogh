import {
  buildJsonPluginConfigSchema,
  definePluginEntry,
} from "openclaw/plugin-sdk/plugin-entry";
import type { OpenClawPluginApi } from "openclaw/plugin-sdk";
import { registerHooks } from "./hooks/index.js";
import { registerCommands } from "./commands/index.js";

const configSchema = buildJsonPluginConfigSchema({
  type: "object",
  additionalProperties: false,
  properties: {
    gatewayUrl: {
      type: "string",
      description: "vangogh MCP gateway URL，例如 http://<网关地址>:8090",
    },
    tokenPath: {
      type: "string",
      default: "~/.vangogh/token",
    },
    stateDir: {
      type: "string",
      default: "~/.vangogh",
    },
  },
});

export default definePluginEntry({
  id: "openclaw-vangogh",
  name: "vangogh",
  description:
    "数据分析团队角色化数据分析插件（openclaw 端）：MySQL 只读 + 角色包动态下发 + 反馈飞轮",
  configSchema,
  register(api: OpenClawPluginApi) {
    registerHooks(api);
    registerCommands(api);
  },
});
