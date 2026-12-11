// Bundle the Electron main process and preload into dist/ (single files, CommonJS).
// Brand constants (JX_*) are injected via `define` by config/brand.ts readers at build time.
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const env = Object.fromEntries(
  Object.entries(process.env).filter(([k]) => k.startsWith('JX_')).map(([k, v]) => [`process.env.${k}`, JSON.stringify(v)]),
);
const common = {
  bundle: true,
  platform: 'node',
  target: 'node22',
  format: 'cjs',
  sourcemap: 'linked',
  external: ['electron', '*.node'],
  define: env,
  logLevel: 'info',
};
await build({ ...common, entryPoints: [path.join(root, 'src/main/index.ts')], outfile: path.join(root, 'dist/main/index.cjs') });
await build({ ...common, entryPoints: [path.join(root, 'src/preload/index.ts')], outfile: path.join(root, 'dist/preload/index.cjs') });
