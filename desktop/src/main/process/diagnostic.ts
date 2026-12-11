// Bounded diagnostic run (the runtime smoke test): stderr tail of 8 KiB, deadline,
// cancellation, and the whole tree killed afterwards.
import type { ManagedChild, SpawnOptions } from '../contracts/index.ts';
import { localServerStrings as S } from '../strings/index.ts';

const TAIL_BYTES = 8192;

export type SpawnManaged = (cmd: string, args: string[], opts: SpawnOptions) => ManagedChild;

export interface DiagnosticOptions {
  cwd?: string;
  env?: Record<string, string>;
  timeoutMs: number;
  isCancelled?: () => boolean;
}

export async function runDiagnostic(
  spawnManaged: SpawnManaged,
  cmd: string,
  args: string[],
  opts: DiagnosticOptions,
): Promise<void> {
  const child = spawnManaged(cmd, args, { cwd: opts.cwd, env: opts.env, pipeOutput: true });
  if (!child.stderr) {
    await child.kill();
    throw new Error(S.diagnosticNoPipe);
  }
  child.stdout?.resume();
  let tail = Buffer.alloc(0);
  const drained = new Promise<void>((resolve) => {
    child.stderr?.on('data', (chunk: Buffer) => {
      tail = Buffer.concat([tail, chunk.subarray(-TAIL_BYTES)]).subarray(-TAIL_BYTES);
    });
    child.stderr?.once('close', resolve);
    child.stderr?.once('error', () => resolve());
  });
  const started = Date.now();
  let code: number | null | undefined;
  let failure: string | undefined;
  void child.exited.then((value) => {
    code = value;
  });
  while (code === undefined) {
    if (opts.isCancelled?.()) {
      failure = S.diagnosticCancelled;
      break;
    }
    if (Date.now() - started >= opts.timeoutMs) {
      failure = S.diagnosticTimeout;
      break;
    }
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  await child.kill();
  await Promise.race([drained, new Promise((resolve) => setTimeout(resolve, 1_000))]);
  if (failure) throw new Error(failure);
  if (code !== 0) throw new Error(`${S.diagnosticFailed}${tail.toString('utf8').trim()}`);
}
