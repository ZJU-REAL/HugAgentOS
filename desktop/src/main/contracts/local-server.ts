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
  /** The shell's browser endpoints, passed to the local server; set before the first start. */
  setBrowserHost(host: BrowserHostEndpoints): void;
  setRuntimeSources(bases: string[]): void;
  /** Install when needed, otherwise start. */
  prepareInBackground(): boolean;
}

export interface BrowserHostEndpoints {
  /** Tokened loopback CDP endpoint for browser workers. */
  cdpEndpoint: string;
  /** Unix socket for skill rendering (render-relay.py); absent where the runtime ships Chromium. */
  renderSocket?: string;
}

export interface ManagedChild {
  readonly pid: number;
  kill(): Promise<void>; // SIGTERM → 3s → SIGKILL / TerminateJobObject
  readonly exited: Promise<number | null>;
  readonly stdout: Readable;
  readonly stderr: Readable;
}

export interface SpawnOptions {
  cwd?: string;
  env?: Record<string, string>;
}

/** What local-server/ needs from the OS (implemented by platform/ over process/). */
export interface LocalServerPlatform {
  readonly target: PayloadTarget;
  spawnManaged(cmd: string, args: string[], opts: SpawnOptions): ManagedChild;
  /** A local server left by an earlier desktop process: macOS `ps`, Linux `/proc`, Windows
   *  native scan of processes whose image is under `root` (process/stale.ts). */
  findStaleServer(root: string, port: number): Promise<number[]>;
  /** Stop a stale server found above with its whole tree: POSIX process group
   *  TERM → 2 s → KILL, Windows `taskkill /T /F`. */
  killStaleServer(pid: number): Promise<void>;
}
