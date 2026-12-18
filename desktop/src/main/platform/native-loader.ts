// Loads desktop/native → hugagent_native.node. Only platform/ loads it.
import { createRequire } from 'node:module';
import { existsSync } from 'node:fs';
import path from 'node:path';
import type { NativeModule } from '../contracts/index.ts';
import { fmt, uiStrings } from '../strings/ui.ts';
import { errorText } from '../util/errors.ts';

let loaded: NativeModule | null = null;

/** Candidate locations: packaged resources first, then the dev tree next to dist/. */
export function nativeModuleCandidates(resourceDir: string, appRoot: string): string[] {
  return [
    path.join(resourceDir, 'native', 'hugagent_native.node'),
    path.join(appRoot, 'native', 'dist', 'hugagent_native.node'),
  ];
}

export class NativeModuleError extends Error {
  readonly modulePath: string;
  constructor(modulePath: string, cause: unknown) {
    super(fmt(uiStrings.nativeModuleMissing, { path: modulePath, error: errorText(cause) }));
    this.name = 'NativeModuleError';
    this.modulePath = modulePath;
  }
}

let override: NativeModule | null = null;
/** Tests inject a fake native module. */
export function setNativeModuleForTesting(fake: NativeModule | null): void {
  override = fake;
  loaded = null;
}

/** Load once; throws NativeModuleError naming the path and cause when it cannot be loaded. */
export function loadNative(resourceDir: string, appRoot: string): NativeModule {
  if (override) return override;
  if (loaded) return loaded;
  const candidates = nativeModuleCandidates(resourceDir, appRoot);
  const found = candidates.find((candidate) => existsSync(candidate));
  const target = found ?? candidates[candidates.length - 1]!;
  try {
    const require = createRequire(path.join(appRoot, 'package.json'));
    loaded = require(target) as NativeModule;
    return loaded;
  } catch (error) {
    throw new NativeModuleError(target, found ? error : new Error('file not found'));
  }
}
