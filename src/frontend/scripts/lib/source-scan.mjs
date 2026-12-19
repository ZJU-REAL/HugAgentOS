import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

export const scriptDir = dirname(dirname(fileURLToPath(import.meta.url)));
export const frontendRoot = join(scriptDir, '..');
export const srcRoot = join(frontendRoot, 'src');
export const repoRoot = join(frontendRoot, '..', '..');
export const ceOverlaySrc = join(repoRoot, 'ce', 'overlay', 'src', 'frontend', 'src');
export const DEFAULT_SKIP_DIRS = new Set(['node_modules', 'dist', 'assets', 'i18n']);

export const toPosix = (p) => p.split(sep).join('/');

export function walkFiles(dir, match, { skipDirs = DEFAULT_SKIP_DIRS, out = [] } = {}) {
  if (!existsSync(dir)) return out;
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, entry.name);
    if (entry.isDirectory()) {
      if (!skipDirs.has(entry.name)) walkFiles(p, match, { skipDirs, out });
    } else if (match(entry.name, p)) {
      out.push(p);
    }
  }
  return out;
}

export function scanSrcAndCe(match, opts) {
  const rows = [];
  for (const file of walkFiles(srcRoot, match, opts)) rows.push({ file, label: toPosix(relative(frontendRoot, file)), rel: toPosix(relative(srcRoot, file)), prefix: '' });
  for (const file of walkFiles(ceOverlaySrc, match, opts)) rows.push({ file, label: 'ce-overlay/' + toPosix(relative(ceOverlaySrc, file)), rel: toPosix(relative(ceOverlaySrc, file)), prefix: 'ce-overlay/' });
  return rows;
}

export function stripComments(text) {
  const blank = (v) => v.replace(/[^\n]/g, ' ');
  return text.replace(/\/\*[\s\S]*?\*\//g, blank).replace(/(^|[^:'"`])\/\/[^\n]*/g, (m, lead) => lead + blank(m.slice(lead.length)));
}

export function readBaseline(path) {
  return existsSync(path) ? JSON.parse(readFileSync(path, 'utf8')) : {};
}

export function writeSortedBaseline(path, data) {
  const sorted = Object.fromEntries(
    Object.keys(data).sort().map((k) => [k, typeof data[k] === 'object' && data[k] !== null ? Object.fromEntries(Object.entries(data[k]).sort()) : data[k]]),
  );
  writeFileSync(path, `${JSON.stringify(sorted, null, 2)}\n`, 'utf8');
  return sorted;
}
