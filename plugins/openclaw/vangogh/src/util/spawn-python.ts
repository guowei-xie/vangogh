import { spawn } from "node:child_process";
import type { SpawnOptions } from "node:child_process";

export type PythonRunResult = {
  exitCode: number;
  stdout: string;
  stderr: string;
};

export type PythonRunOptions = {
  sharedDir: string;
  cwd?: string;
  env?: NodeJS.ProcessEnv;
  timeoutMs?: number;
};

export async function runPython(
  args: string[],
  opts: PythonRunOptions,
): Promise<PythonRunResult> {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    ...(opts.env ?? {}),
    PYTHONPATH: [opts.sharedDir, process.env.PYTHONPATH ?? ""]
      .filter(Boolean)
      .join(":"),
  };
  const spawnOpts: SpawnOptions = {
    cwd: opts.cwd,
    env,
    stdio: ["ignore", "pipe", "pipe"],
  };
  return new Promise<PythonRunResult>((resolveResult, rejectResult) => {
    const python = process.env.VANGOGH_PYTHON ?? "python3";
    const child = spawn(python, args, spawnOpts);
    let stdout = "";
    let stderr = "";
    child.stdout?.on("data", (chunk: Buffer) => {
      stdout += chunk.toString("utf8");
    });
    child.stderr?.on("data", (chunk: Buffer) => {
      stderr += chunk.toString("utf8");
    });
    let timer: NodeJS.Timeout | undefined;
    if (opts.timeoutMs && opts.timeoutMs > 0) {
      timer = setTimeout(() => {
        child.kill("SIGTERM");
      }, opts.timeoutMs);
    }
    child.on("error", (err) => {
      if (timer) clearTimeout(timer);
      rejectResult(err);
    });
    child.on("close", (code) => {
      if (timer) clearTimeout(timer);
      resolveResult({ exitCode: code ?? -1, stdout, stderr });
    });
  });
}
