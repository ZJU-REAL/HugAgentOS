// Bundles the test entry (real shell + fakes) to test/electron/.dist/main.cjs, plus the preload.
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const desktop = path.resolve(here, '..', '..', '..');
const common = { bundle: true, platform: 'node', target: 'node22', format: 'cjs', external: ['electron', '*.node'], logLevel: 'warning' };
await build({ ...common, entryPoints: [path.join(here, 'main.ts')], outfile: path.join(here, 'dist', 'main.cjs') });
await build({ ...common, entryPoints: [path.join(desktop, 'src/preload/index.ts')], outfile: path.join(desktop, 'dist/preload/index.cjs') });
