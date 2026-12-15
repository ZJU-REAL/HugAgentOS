// `node --test desktop/test/parity/` resolves the folder as a module: load every parity test from here.
// (`node --test "desktop/test/parity/*.test.ts"` runs the same files as separate processes.)
import { readdirSync } from 'node:fs';
import { dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
for (const name of readdirSync(here).filter((n) => n.endsWith('.test.ts')).sort()) {
  await import(new URL(name, import.meta.url).href);
}
