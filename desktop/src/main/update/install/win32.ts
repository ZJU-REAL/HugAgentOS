// Windows: launch the NSIS installer in passive update mode
// (`/P /R /UPDATE /ARGS <current args>`), then exit; `/R` relaunches the app afterwards.
import { spawn } from 'node:child_process';
import { app } from 'electron';

/** Arguments passed on to the NSIS installer; Node quotes each one (and the installer path). */
export function nsisArgs(currentArgs: string[]): string[] {
  return ['/P', '/R', '/UPDATE', '/ARGS', ...currentArgs];
}

export async function installWin32(pkg: string): Promise<never> {
  const args = nsisArgs(process.argv.slice(1));
  await new Promise<void>((resolve, reject) => {
    const child = spawn(pkg, args, { detached: true, stdio: 'ignore' });
    child.once('error', reject);
    child.once('spawn', () => { child.unref(); resolve(); });
  });
  app.exit(0);
  return new Promise<never>(() => {});
}
