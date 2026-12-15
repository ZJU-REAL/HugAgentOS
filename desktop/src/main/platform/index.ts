// Platform adapter selector: the ONLY module that reads process.platform (lint rule).
import { createDarwinAdapter } from './darwin.ts';
import { createLinuxAdapter } from './linux.ts';
import type { ShellPlatform } from './types.ts';
import { createWin32Adapter } from './win32.ts';

export type { ShellPlatform } from './types.ts';

/** The adapter for this OS and CPU. */
export function selectPlatform(): ShellPlatform {
  const { platform: os, arch } = process;
  if (os === 'darwin') return createDarwinAdapter(arch);
  if (os === 'win32') return createWin32Adapter();
  if (os === 'linux') return createLinuxAdapter(arch);
  throw new Error(`unsupported platform: ${os}`);
}
