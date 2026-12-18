// POSIX managed children: own process group, SIGTERM → 3 s → SIGKILL to the whole group.
import { spawn, type ChildProcess } from 'node:child_process';
import { closeSync, openSync } from 'node:fs';
import type { ManagedChild, SpawnOptions } from '../contracts/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { errorText } from '../util/errors.ts';

const STOP_GRACE_MS = 3_000;

function errno(error: unknown): string | undefined {
  return (error as NodeJS.ErrnoException | null)?.code;
}

/** Signal a whole process group; a group that is already gone is not an error. */
export function signalGroup(pid: number, signal: NodeJS.Signals, leaderExited = false): void {
  try {
    process.kill(-pid, signal);
  } catch (error) {
    const code = errno(error);
    // macOS answers EPERM when nothing alive is left in the group of an exited leader.
    if (code === 'ESRCH' || (code === 'EPERM' && leaderExited)) return;
    throw new Error(`${S.signalGroupFailed}${errorText(error)}`);
  }
}

export function processExists(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return errno(error) === 'EPERM';
  }
}

export type Stdio = 'ignore' | 'pipe' | number;

export function outputStdio(opts: SpawnOptions): { stdout: Stdio; stderr: Stdio; close(): void } {
  const fds: number[] = [];
  const pick = (file: string | undefined): Stdio => {
    if (file) {
      const fd = openSync(file, 'a');
      fds.push(fd);
      return fd;
    }
    return opts.pipeOutput ? 'pipe' : 'ignore';
  };
  const stdout = pick(opts.stdoutFile);
  const stderr = opts.stderrFile && opts.stderrFile === opts.stdoutFile ? stdout : pick(opts.stderrFile);
  return { stdout, stderr, close: () => fds.forEach((fd) => closeSync(fd)) };
}

export interface Exit {
  exited: Promise<number | null>;
  isExited(): boolean;
}

export function watchExit(child: ChildProcess, onExit: () => void): Exit {
  let done = false;
  const exited = new Promise<number | null>((resolve) => {
    child.once('exit', (code) => {
      done = true;
      try {
        onExit();
      } catch {
        // Cleanup of an exited child is best effort; the exit code is what matters.
      }
      resolve(code);
    });
  });
  return { exited, isExited: () => done };
}

export function waitFor(promise: Promise<unknown>, ms: number): Promise<boolean> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), ms);
    promise.then(() => {
      clearTimeout(timer);
      resolve(true);
    });
  });
}

export function spawnFailed(child: ChildProcess, cmd: string): never {
  child.on('error', () => {});
  throw new Error(`${S.spawnFailed}spawn ${cmd} ENOENT`);
}

export function spawnPosixGroup(cmd: string, args: string[], opts: SpawnOptions): ManagedChild {
  const stdio = outputStdio(opts);
  let child: ChildProcess;
  try {
    child = spawn(cmd, args, {
      cwd: opts.cwd,
      env: opts.env,
      detached: true, // setsid → the child leads its own process group
      stdio: ['ignore', stdio.stdout, stdio.stderr],
    });
  } finally {
    stdio.close();
  }
  if (child.pid === undefined) spawnFailed(child, cmd);
  const pid = child.pid;
  child.on('error', () => {});
  // The leader exiting does not imply its children exited: sidecars may ignore TERM and
  // keep the group alive. Health monitoring owns that cleanup too, not just stop().
  const exit = watchExit(child, () => signalGroup(pid, 'SIGKILL', true));
  let stopping: Promise<void> | null = null;
  const kill = (): Promise<void> => {
    stopping ??= (async () => {
      if (!exit.isExited()) {
        signalGroup(pid, 'SIGTERM');
        await waitFor(exit.exited, STOP_GRACE_MS);
      }
      signalGroup(pid, 'SIGKILL', exit.isExited());
      await exit.exited;
    })();
    return stopping;
  };
  return { pid, kill, exited: exit.exited, stdout: child.stdout, stderr: child.stderr };
}

/** Stop a stale server left by an earlier run (POSIX). */
export async function killStalePosix(pid: number): Promise<void> {
  try {
    signalGroup(pid, 'SIGTERM');
  } catch {
    // Matches the macOS reference: a failed TERM still falls through to KILL.
  }
  for (let i = 0; i < 20; i += 1) {
    if (!processExists(pid)) return;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  try {
    signalGroup(pid, 'SIGKILL');
  } catch {
    // Checked below.
  }
  await new Promise((resolve) => setTimeout(resolve, 50));
  if (processExists(pid)) throw new Error(S.staleNotStopped);
}
