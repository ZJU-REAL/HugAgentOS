// Windows: launch the NSIS installer in passive update mode
// (`/P /R /UPDATE /ARGS <current args>`); `/R` relaunches the app afterwards.
import { spawn } from 'node:child_process';

/** Arguments passed on to the NSIS installer; Node quotes each one (and the installer path). */
function nsisArgs(currentArgs: string[]): string[] {
  return ['/P', '/R', '/UPDATE', '/ARGS', ...currentArgs];
}

export async function installWin32(pkg: string): Promise<'exit'> {
  const args = nsisArgs(process.argv.slice(1));
  await new Promise<void>((resolve, reject) => {
    const child = spawn(pkg, args, { detached: true, stdio: 'ignore' });
    child.once('error', reject);
    child.once('spawn', () => { child.unref(); resolve(); });
  });
  return 'exit';
}
