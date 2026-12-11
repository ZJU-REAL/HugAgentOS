// Managed child processes. Generic POSIX spawn/tree-kill helpers;
// the Windows Job Object variant is wired via platform/win32.ts with the native module.
export { spawnPosixGroup, processExists, killStalePosix } from './posix.ts';
export { spawnWindowsJob, killStaleWindows } from './windows.ts';
export { findStaleServerPs, findStaleServerProc, findStaleServerWindows, serverCommandMatches, parsePs } from './stale.ts';
export { runDiagnostic, type SpawnManaged } from './diagnostic.ts';
