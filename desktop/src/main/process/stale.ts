// Find a local server left running by an earlier desktop process.
// macOS `ps`, Linux `/proc`, Windows process scan through the native module.
import { execFile } from 'node:child_process';
import { readFile, readdir, readlink } from 'node:fs/promises';
import path from 'node:path';
import type { NativeModule } from '../contracts/index.ts';
import { localServerStrings as S } from '../strings/local-server.ts';
import { attempt } from '../util/errors.ts';

/** Whether a macOS/Linux command line is this install's server on this port. */
export function serverCommandMatches(commandLine: string, installRoot: string, port: number): boolean {
  return (
    commandLine.includes(installRoot) &&
    commandLine.includes('cli.py') &&
    commandLine.includes(' serve') &&
    commandLine.includes(`--port ${port}`)
  );
}

/** Parse `ps -axo pid=,command=` output. */
export function parsePs(output: string): Array<{ pid: number; command: string }> {
  const rows: Array<{ pid: number; command: string }> = [];
  for (const line of output.split('\n')) {
    const match = /^\s*(\d+)\s+(.*)$/.exec(line);
    if (match) rows.push({ pid: Number(match[1]), command: match[2] ?? '' });
  }
  return rows;
}

/** macOS: every process whose command line is this install's server on this port. */
export function findStaleServerPs(installRoot: string, port: number): Promise<number[]> {
  return new Promise((resolve, reject) => {
    execFile('/bin/ps', ['-axo', 'pid=,command='], { maxBuffer: 64 * 1024 * 1024 }, (error, stdout) => {
      if (error) {
        reject(new Error(`${S.staleCheckFailed}${error.message}`));
        return;
      }
      resolve(
        parsePs(stdout)
          .filter((row) => row.pid !== process.pid && serverCommandMatches(row.command, installRoot, port))
          .map((row) => row.pid),
      );
    });
  });
}

/** /proc entries read at once: enough to overlap the reads, few enough to stay under fd limits. */
const PROC_SCAN_BATCH = 32;

async function procEntryMatches(procRoot: string, name: string, root: string, installRoot: string, port: number): Promise<boolean> {
  const dir = path.join(procRoot, name);
  const executable = await readlink(path.join(dir, 'exe')).catch(() => null);
  if (!executable || !(executable === root || executable.startsWith(root + path.sep))) return false;
  const commandLine = (await readFile(path.join(dir, 'cmdline')).catch(() => Buffer.alloc(0)))
    .toString('utf8')
    .replaceAll('\0', ' ');
  return serverCommandMatches(commandLine, installRoot, port);
}

/** Linux: `/proc/<pid>/exe` inside the install root and a matching command line. */
export async function findStaleServerProc(installRoot: string, port: number, procRoot = '/proc'): Promise<number[]> {
  const root = path.resolve(installRoot);
  const names = (await readdir(procRoot).catch(() => [] as string[]))
    .filter((name) => /^\d+$/.test(name) && Number(name) !== process.pid);
  const pids: number[] = [];
  for (let start = 0; start < names.length; start += PROC_SCAN_BATCH) {
    const batch = names.slice(start, start + PROC_SCAN_BATCH);
    const matches = await Promise.all(batch.map((name) => procEntryMatches(procRoot, name, root, installRoot, port)));
    batch.forEach((name, index) => {
      if (matches[index]) pids.push(Number(name));
    });
  }
  return pids;
}

/** Windows: every process whose image lives under the install root. */
export async function findStaleServerWindows(installRoot: string, native: NativeModule): Promise<number[]> {
  const pids = attempt(S.runningCheckFailed, () => native.findProcessesByExecutable(path.win32.resolve(installRoot)));
  return pids.filter((pid) => pid !== process.pid);
}
