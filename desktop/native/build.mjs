// Build desktop/native into dist/hugagent_native.node.
//   node native/build.mjs                 release build for the host
//   node native/build.mjs --debug         debug build
//   node native/build.mjs --target x86_64-pc-windows-msvc
// Suggested npm script (package.json belongs to update-packaging):
//   "native:build": "node native/build.mjs"
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const debug = args.includes('--debug');
const targetIndex = args.indexOf('--target');
const target = targetIndex >= 0 ? args[targetIndex + 1] : undefined;
if (targetIndex >= 0 && !target) throw new Error('--target needs a Rust target triple');

const cargoArgs = ['build', '--manifest-path', path.join(root, 'Cargo.toml')];
if (!debug) cargoArgs.push('--release');
if (target) cargoArgs.push('--target', target);
const result = spawnSync('cargo', cargoArgs, { stdio: 'inherit' });
if (result.status !== 0) process.exit(result.status ?? 1);

const os = target
  ? target.includes('windows') ? 'win32' : target.includes('apple') ? 'darwin' : 'linux'
  : process.platform;
const library = os === 'win32' ? 'hugagent_native.dll' : os === 'darwin' ? 'libhugagent_native.dylib' : 'libhugagent_native.so';
const outDir = path.join(root, 'target', ...(target ? [target] : []), debug ? 'debug' : 'release');
mkdirSync(path.join(root, 'dist'), { recursive: true });
const output = path.join(root, 'dist', 'hugagent_native.node');
copyFileSync(path.join(outDir, library), output);
console.log(`native: ${output}`);
