// Contract: offline local server, payload and managed processes.

import type { Readable } from 'node:stream';

export type PayloadTarget =
  | 'windows-x86_64'
  | 'darwin-aarch64'
  | 'darwin-x86_64'
  | 'linux-x86_64'
  | 'linux-aarch64'
  | 'unsupported';

/** Same JSON shape as LocalServerStatus (serialized to the setup page). */
export interface LocalServerStatus {
  phase: string;
  progress: number;
  message: string;
  logs: string[];
  installed: boolean;
  ready: boolean;
  supported: boolean;
  server_base: string;
}

export interface LocalServerManager {
  readonly serverBase: string; // http://127.0.0.1:<brand.localServerPort>
  isInstalled(): boolean;
  needsInstall(): boolean;
  installInBackground(): void;
  startInBackground(): void;
  /** Synchronous-enough stop used from before-quit; resolves when the process tree is gone. */
  stop(): Promise<void>;
  isReady(): Promise<boolean>;
  reportedReady(): boolean;
  snapshot(): LocalServerStatus;
  readyGeneration(): number;
  /** Fires on every status/ready_generation change. */
  subscribe(listener: () => void): () => void;
  /** Wake subscribers without a status change (bridge/session updates). */
  notifyChanged(): void;
  setBridgeSecret(secret: string): void;
  setRuntimeSources(bases: string[]): void;
  /** Install when needed, otherwise start. */
  prepareInBackground(): boolean;
}

export interface ManagedChild {
  readonly pid: number;
  kill(): Promise<void>; // SIGTERM → 3s → SIGKILL / TerminateJobObject
  readonly exited: Promise<number | null>;
  /** Set when spawned with `pipeOutput` (added by runtime: the shell owns the rotating log). */
  readonly stdout?: Readable | null;
  readonly stderr?: Readable | null;
}

export interface SpawnOptions {
  cwd?: string;
  env?: Record<string, string>;
  stdoutFile?: string;
  stderrFile?: string;
  /** Pipe stdout/stderr to `ManagedChild.stdout/stderr` (ignored for a stream that has a file). */
  pipeOutput?: boolean;
}
