// Windows managed children: hidden console, the whole tree in a KILL_ON_JOB_CLOSE Job Object.
import { execFile, spawn, type ChildProcess } from 'node:child_process';
import type { ManagedChild, NativeModule, SpawnOptions } from '../contracts/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { outputStdio, spawnFailed, watchExit } from './posix.ts';

export function spawnWindowsJob(cmd: string, args: string[], opts: SpawnOptions, native: NativeModule): ManagedChild {
  const job = native.jobCreate();
  const release = (): void => {
    try {
      native.jobClose?.(job);
    } catch {
      // Closing an already closed job is harmless.
    }
  };
  const stdio = outputStdio(opts);
  let child: ChildProcess;
  try {
    child = spawn(cmd, args, {
      cwd: opts.cwd,
      env: opts.env,
      windowsHide: true, // CREATE_NO_WINDOW: no black console for python.exe / powershell.exe
      stdio: ['ignore', stdio.stdout, stdio.stderr],
    });
  } catch (error) {
    release();
    throw error;
  } finally {
    stdio.close();
  }
  if (child.pid === undefined) {
    release();
    spawnFailed(child, cmd);
  }
  const pid = child.pid;
  child.on('error', () => {});
  try {
    native.jobAssign(job, pid);
  } catch (error) {
    child.kill();
    release();
    throw error;
  }
  const exit = watchExit(child, () => {
    native.jobTerminate(job);
    release();
  });
  let stopping: Promise<void> | null = null;
  const kill = (): Promise<void> => {
    stopping ??= (async () => {
      if (!exit.isExited()) native.jobTerminate(job);
      await exit.exited;
    })();
    return stopping;
  };
  return { pid, kill, exited: exit.exited, stdout: child.stdout, stderr: child.stderr };
}

/** taskkill the tree of a stale server. */
export function killStaleWindows(pid: number): Promise<void> {
  return new Promise((resolve, reject) => {
    execFile('taskkill.exe', ['/PID', String(pid), '/T', '/F'], { windowsHide: true }, (error) => {
      const code = error ? (error as { code?: unknown }).code : 0;
      // 128: the process is already gone.
      if (code === 0 || code === 128) resolve();
      else if (typeof code === 'number') reject(new Error(S.staleKillFailed(code)));
      else reject(new Error(`${S.staleKillUnavailable}${error?.message ?? ''}`));
    });
  });
}
