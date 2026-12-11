#!/usr/bin/env node
// Pixel comparison of two shot folders (same file names), e.g. the committed baseline vs a fresh capture.
//
//   node desktop/test/visual/compare.mjs <baselineDir> <candidateDir> [--tolerance 24] [--max-ratio 0.001]
//        [--diff <dir>] [--report-only]
//
// A pixel differs when any RGBA channel differs by more than --tolerance (0–255). A shot fails when the share of
// differing pixels exceeds --max-ratio. Windows (Chromium in both) is held to the default
// threshold; macOS (WebKit → Chromium) cannot match pixel for pixel, so run it with --report-only
// and review the diff images by hand. --diff writes <name>.diff.png: differing pixels red over a faded baseline.
// Exit code: 1 if any shot fails (unless --report-only), 2 on missing/mismatched files.
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { decodePng, encodePng } from './png.mjs';

const args = process.argv.slice(2);
const flag = (name, fallback) => { const i = args.indexOf(`--${name}`); return i >= 0 ? args[i + 1] : fallback; };
const VALUE_FLAGS = new Set(['--tolerance', '--max-ratio', '--diff']);
const positional = args.filter((a, i) => !a.startsWith('--') && !VALUE_FLAGS.has(args[i - 1] ?? ''));
const [baseDir, candDir] = positional;
if (!baseDir || !candDir) {
  console.error('usage: compare.mjs <baselineDir> <candidateDir> [--tolerance N] [--max-ratio R] [--diff dir] [--report-only]');
  process.exit(2);
}
const tolerance = Number(flag('tolerance', '24'));
const maxRatio = Number(flag('max-ratio', '0.001'));
const diffDir = flag('diff');
const reportOnly = args.includes('--report-only');

export function comparePixels(a, b, tol) {
  if (a.width !== b.width || a.height !== b.height) return { sizeMismatch: true, differing: a.width * a.height, ratio: 1 };
  let differing = 0;
  const mask = new Uint8Array(a.width * a.height);
  for (let i = 0; i < mask.length; i++) {
    const o = i * 4;
    if (Math.abs(a.data[o] - b.data[o]) > tol || Math.abs(a.data[o + 1] - b.data[o + 1]) > tol ||
        Math.abs(a.data[o + 2] - b.data[o + 2]) > tol || Math.abs(a.data[o + 3] - b.data[o + 3]) > tol) { mask[i] = 1; differing++; }
  }
  return { sizeMismatch: false, differing, ratio: differing / mask.length, mask };
}

function diffImage(base, mask) {
  const data = new Uint8Array(base.data.length);
  for (let i = 0; i < mask.length; i++) {
    const o = i * 4;
    if (mask[i]) { data[o] = 255; data[o + 1] = 0; data[o + 2] = 0; data[o + 3] = 255; continue; }
    const g = (base.data[o] + base.data[o + 1] + base.data[o + 2]) / 3;
    const faded = 255 - (255 - g) * 0.25;
    data[o] = faded; data[o + 1] = faded; data[o + 2] = faded; data[o + 3] = 255;
  }
  return { width: base.width, height: base.height, data };
}

const names = readdirSync(baseDir).filter((n) => n.endsWith('.png')).sort();
let failed = 0; let missing = 0;
if (diffDir) mkdirSync(diffDir, { recursive: true });
for (const name of names) {
  const candPath = join(candDir, name);
  if (!existsSync(candPath)) { console.log(`MISSING  ${name}`); missing++; continue; }
  const base = decodePng(readFileSync(join(baseDir, name)));
  const cand = decodePng(readFileSync(candPath));
  const result = comparePixels(base, cand, tolerance);
  if (result.sizeMismatch) {
    console.log(`SIZE     ${name}  ${base.width}x${base.height} vs ${cand.width}x${cand.height}`);
    missing++; continue;
  }
  const ok = result.ratio <= maxRatio;
  if (!ok) failed++;
  console.log(`${ok ? 'ok      ' : 'DIFF    '} ${name}  ${(result.ratio * 100).toFixed(3)}% (${result.differing} px)`);
  if (diffDir && result.differing > 0) writeFileSync(join(diffDir, name.replace(/\.png$/, '.diff.png')), encodePng(diffImage(base, result.mask)));
}
for (const name of readdirSync(candDir).filter((n) => n.endsWith('.png') && !names.includes(n))) console.log(`EXTRA    ${name}`);
console.log(`${names.length} shots, ${failed} over ${(maxRatio * 100).toFixed(3)}% (tolerance ${tolerance}), ${missing} missing/mismatched`);
process.exit(missing ? 2 : failed && !reportOnly ? 1 : 0);
