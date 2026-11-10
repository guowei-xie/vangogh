import type { OpenClawPluginApi } from "openclaw/plugin-sdk";
import { registerAskCommand } from "./ask.js";
import { registerDoctorCommand } from "./doctor.js";
import { registerCollectCommand } from "./collect.js";

const COMMAND_NAMES = [
  "vangogh-ask",
  "vangogh-doctor",
  "vangogh-collect",
] as const;

export function registerCommands(api: OpenClawPluginApi): void {
  api.registerCli(
    (ctx) => {
      registerAskCommand(ctx);
      registerDoctorCommand(ctx);
      registerCollectCommand(ctx);
    },
    { commands: [...COMMAND_NAMES] },
  );
}
