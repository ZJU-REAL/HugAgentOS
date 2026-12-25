import { build } from 'esbuild';
import { spawnSync } from 'node:child_process';
import { mkdir } from 'node:fs/promises';
import { basename, resolve } from 'node:path';

const rawArgs = process.argv.slice(2);
const flags = new Set();
const externals = [];
const entries = [];
for (const arg of rawArgs) {
  if (arg.startsWith('--external=')) externals.push(arg.slice('--external='.length));
  else if (arg.startsWith('--')) flags.add(arg);
  else entries.push(arg.startsWith('scripts/') ? arg : `scripts/${arg}`);
}
if (!entries.length) throw new Error('Usage: node scripts/run-ts-test.mjs [--zh] [--react] [--split] [--css] [--jsx] [--external=pkg] <file...>');

const useReact = flags.has('--react');
const splitting = flags.has('--split');
const multi = entries.length > 1;
const stem = basename(entries[0]).replace(/\.tsx?$/, '');
const tmpRoot = resolve('node_modules/.tmp');
const outdir = resolve(tmpRoot, stem);
await mkdir(splitting || multi ? outdir : tmpRoot, { recursive: true });

const envDefine = flags.has('--zh') ? '{"VITE_DEFAULT_LANGUAGE":"zh-CN"}' : '{}';
const opts = {
  entryPoints: entries,
  bundle: true,
  platform: 'node',
  format: 'esm',
  define: { 'import.meta.env': envDefine },
  ...(useReact || flags.has('--jsx') ? { jsx: 'automatic' } : {}),
  ...(useReact ? {
    packages: 'external',
    alias: { 'dayjs/plugin/utc': 'dayjs/plugin/utc.js', 'dayjs/plugin/timezone': 'dayjs/plugin/timezone.js' },
    loader: { '.css': 'empty' },
  } : {}),
  ...(flags.has('--css') && !useReact ? { loader: { '.css': 'empty' } } : {}),
  ...(externals.length ? { external: externals } : {}),
  ...(splitting || multi ? { outdir, outExtension: { '.js': '.mjs' }, ...(splitting ? { splitting: true } : {}) } : { outfile: resolve(tmpRoot, `${stem}.mjs`) }),
};

await build(opts);
const outputs = splitting || multi
  ? entries.map((e) => resolve(outdir, `${basename(e).replace(/\.tsx?$/, '')}.mjs`))
  : [opts.outfile];
for (const out of outputs) {
  const res = spawnSync(process.execPath, [out], { stdio: 'inherit' });
  if (res.status !== 0) process.exit(res.status ?? 1);
}
