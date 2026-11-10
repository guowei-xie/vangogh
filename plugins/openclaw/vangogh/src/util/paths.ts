import { homedir } from "node:os";
import { resolve, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export function expandHome(p: string): string {
  if (!p) return p;
  if (p === "~") return homedir();
  if (p.startsWith("~/")) return join(homedir(), p.slice(2));
  return p;
}

export function resolveStateDir(configured?: string): string {
  return expandHome(configured ?? "~/.vangogh");
}

export function resolveTokenPath(configured?: string): string {
  return expandHome(configured ?? "~/.vangogh/token");
}

export function pluginRoot(metaUrl: string): string {
  return resolve(dirname(fileURLToPath(metaUrl)), "..");
}

export function sharedDir(pluginRootDir: string): string {
  return resolve(pluginRootDir, "scripts", "_shared");
}
