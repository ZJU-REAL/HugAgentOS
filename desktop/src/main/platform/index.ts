// Platform adapter selector: the ONLY module that reads process.platform (lint rule).
import { createDarwinAdapter } from './darwin.ts';
import { createLinuxAdapter } from './linux.ts';
import type { ShellPlatform } from './types.ts';
import { createWin32Adapter } from './win32.ts';

export type { ShellPlatform } from './types.ts';

let current: ShellPlatform | null = null;

export function selectPlatform(os: string = process.platform, arch: string = process.arch): ShellPlatform {
  if (os === 'darwin') return createDarwinAdapter(arch);
  if (os === 'win32') return createWin32Adapter(arch);
  if (os === 'linux') return createLinuxAdapter(arch);
  throw new Error(`unsupported platform: ${os}`);
}

/** Process-wide adapter. */
export function platform(): ShellPlatform {
  current ??= selectPlatform();
  return current;
}
