// Bundle the Electron main process into dist/main/index.cjs (single file, CommonJS).
// Brand constants (JX_*) are injected via `define` for the config/brand.ts readers at build time.
// A JX_* name the source reads but the build does not set becomes `undefined`, so the packaged app
// takes the brand default and never reads that name from the user's environment.
import { build } from 'esbuild';
import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));

function referencedBuildValues(dir) {
  const names = new Set();
  for (const entry of readdirSync(dir, { withFileTypes: true, recursive: true })) {
    if (!entry.isFile() || !entry.name.endsWith('.ts')) continue;
    const source = readFileSync(path.join(entry.parentPath, entry.name), 'utf8');
    for (const match of source.matchAll(/process\.env\.(JX_[A-Z0-9_]+)/g)) names.add(match[1]);
  }
  return names;
}

const define = {};
for (const name of referencedBuildValues(path.join(root, 'src'))) define[`process.env.${name}`] = 'undefined';
for (const [name, value] of Object.entries(process.env)) {
  if (name.startsWith('JX_')) define[`process.env.${name}`] = JSON.stringify(value);
}

await build({
  bundle: true,
  platform: 'node',
  target: 'node22',
  format: 'cjs',
  sourcemap: 'linked',
  external: ['electron', '*.node'],
  define,
  logLevel: 'info',
  entryPoints: [path.join(root, 'src/main/index.ts')],
  outfile: path.join(root, 'dist/main/index.cjs'),
});
