// Shared state of the local-server manager: status, subscribers, ready generation, child.
import { createWriteStream, mkdirSync, type WriteStream } from 'node:fs';
import path from 'node:path';
import type { BrowserHostEndpoints, LocalServerStatus, ManagedChild, PayloadTarget, SpawnOptions } from '../contracts/index.ts';
import { type Layout, type PayloadPaths, resolvedActive } from '../payload/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { probeHealth } from './health.ts';
import { tailFile } from './logging.ts';

export const MAX_LOG_LINES = 80;

export interface ManagerConfig {
  root: string;
  dataRoot: string;
  bundleArchive: string;
  bundleManifest: string;
  runtimeArchive: string;
  runtimeManifest: string;
  target: PayloadTarget;
  layout: Layout;
  port: number;
  serverBase: string;
  serviceName: string;
  scriptRunnerPort: number;
  mcpPortOffset: number;
  spawnManaged: (cmd: string, args: string[], opts: SpawnOptions) => ManagedChild;
  findStaleServer: (root: string, port: number) => Promise<number[]>;
  killStaleServer: (pid: number) => Promise<void>;
  /** Overridable for tests. */
  probe?: () => Promise<void>;
  baseEnv?: Record<string, string>;
}

export interface OwnChild {
  child: ManagedChild;
  exitCode: number | null | undefined; // undefined while running
}

export class ManagerState {
  readonly config: ManagerConfig;
  status: LocalServerStatus;
  child: OwnChild | null = null;
  readyGeneration = 0;
  readyChildPid: number | null = null;
  installRunning = false;
  shuttingDown = false;
  /** A data rollback in progress; never rejects. */
  restoring: Promise<void> = Promise.resolve();
  healthMonitor = false;
  readyCache: { at: number; ready: boolean } | null = null;
  bridgeSecret: string | null = null;
  browserHost: BrowserHostEndpoints | null = null;
  runtimeSources: string[] | null = null;
  private listeners = new Set<() => void>();
  private startChain: Promise<unknown> = Promise.resolve();
  /** installer.log, appended through one handle; reopened after closeLog() or a write error. */
  private logStream: WriteStream | null = null;

  constructor(config: ManagerConfig) {
    this.config = config;
    this.status = {
      phase: 'idle',
      progress: 0,
      message: S.notInstalled,
      logs: tailFile(this.installerLogPath(), MAX_LOG_LINES),
      installed: this.isInstalled(),
      ready: false,
      supported: config.target !== 'unsupported',
      server_base: config.serverBase,
    };
  }

  payloadPaths(runtimeArchive = this.config.runtimeArchive): PayloadPaths {
    return {
      layout: this.config.layout,
      target: this.config.target,
      sourceArchive: this.config.bundleArchive,
      sourceManifest: this.config.bundleManifest,
      runtimeArchive,
      runtimeManifest: this.config.runtimeManifest,
    };
  }

  logPath(): string {
    return path.join(this.config.root, 'logs', 'server.log');
  }
  installerLogPath(): string {
    return path.join(this.config.root, 'logs', 'installer.log');
  }
  pidPath(): string {
    return path.join(this.config.root, 'server.pid');
  }
  /** Capability store root (skills/ plugins/ agents/ mcp.json): the parent of local-server. */
  capabilityRoot(): string {
    return path.dirname(this.config.root);
  }
  nodeRuntimeDir(): string {
    return path.join(this.config.root, 'tools', 'node');
  }

  isInstalled(): boolean {
    try {
      return resolvedActive(this.config.layout) !== null;
    } catch {
      return false;
    }
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** Something observable changed (status, logs, bridge state): wake subscribers. */
  notifyChanged(): void {
    for (const listener of [...this.listeners]) {
      try {
        listener();
      } catch {
        // A failing subscriber must not stop the others.
      }
    }
  }

  update(phase: string, progress: number, message: string): void {
    const status = this.status;
    status.phase = phase;
    status.progress = Math.max(0, Math.min(100, Math.round(progress)));
    status.message = message;
    if (phase === 'ready') status.installed = true;
    const wasReady = status.ready;
    status.ready = phase === 'ready';
    // A not-ready → ready edge on a new child is a (re)start. The same child coming back
    // after missed health checks kept its memory-only state.
    if (!wasReady && status.ready && this.recordReadyChild()) this.readyGeneration += 1;
    this.notifyChanged();
  }

  private recordReadyChild(): boolean {
    const pid = this.child?.child.pid ?? null;
    const restarted = pid === null || this.readyChildPid !== pid;
    this.readyChildPid = pid;
    return restarted;
  }

  private logWriter(): WriteStream | null {
    if (this.logStream) return this.logStream;
    try {
      mkdirSync(path.dirname(this.installerLogPath()), { recursive: true });
    } catch {
      return null;
    }
    const stream = createWriteStream(this.installerLogPath(), { flags: 'a' });
    stream.on('error', () => {
      // The status frame still carries the lines; the next append opens a fresh handle.
      if (this.logStream === stream) this.logStream = null;
      stream.destroy();
    });
    this.logStream = stream;
    return stream;
  }

  appendLog(line: string): void {
    this.appendLogs([line]);
  }

  /** Append several lines with a single subscriber wake-up (crash tails). */
  appendLogs(lines: Iterable<string>): void {
    const kept = [...lines].filter((line) => line.trim());
    if (kept.length === 0) return;
    this.logWriter()?.write(`${kept.join('\n')}\n`);
    this.status.logs = [...this.status.logs, ...kept].slice(-MAX_LOG_LINES);
    this.notifyChanged();
  }

  /** Flush and close installer.log (before it is truncated); the next append reopens it. */
  closeLog(): Promise<void> {
    const stream = this.logStream;
    this.logStream = null;
    if (!stream || stream.destroyed) return Promise.resolve();
    return new Promise((resolve) => {
      stream.once('close', () => resolve());
      stream.end();
    });
  }

  childAlive(): boolean {
    return this.child !== null && this.child.exitCode === undefined;
  }

  probeHealth(): Promise<void> {
    return this.config.probe ? this.config.probe() : probeHealth(this.config.serverBase, this.config.serviceName);
  }

  probeReady(): Promise<boolean> {
    return this.probeHealth().then(() => true, () => false);
  }

  async isReady(): Promise<boolean> {
    const cached = this.readyCache;
    if (cached && Date.now() - cached.at < 1_000) return cached.ready;
    const ready = await this.probeReady();
    this.readyCache = { at: Date.now(), ready };
    return ready;
  }

  /** Serialise start routines. */
  withStartLock<T>(task: () => Promise<T>): Promise<T> {
    const run = this.startChain.then(task, task);
    this.startChain = run.catch(() => {});
    return run;
  }
}
