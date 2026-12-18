// The browser runs in the shell, outside the worker's OS sandbox: downloads it writes stay inside the
// roots the worker can reach itself (system temp, data root).
import { realpathSync } from 'node:fs';
import path from 'node:path';

function real(target: string): string {
  // A download directory may not exist yet: resolve the nearest existing ancestor.
  const missing: string[] = [];
  let current = path.resolve(target);
  for (;;) {
    try {
      return path.join(realpathSync.native(current), ...missing.reverse());
    } catch {
      const parent = path.dirname(current);
      if (parent === current) return path.resolve(target);
      missing.push(path.basename(current));
      current = parent;
    }
  }
}

export interface PathGuard {
  allows(target: string): boolean;
}

export function createPathGuard(roots: string[]): PathGuard {
  const resolved = [...new Set(roots.filter(Boolean).map(real))];
  return {
    allows(target) {
      if (!path.isAbsolute(target)) return false;
      const candidate = real(target);
      return resolved.some((root) => {
        const rel = path.relative(root, candidate);
        return rel !== '..' && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel);
      });
    },
  };
}
