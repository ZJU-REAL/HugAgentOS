#!/usr/bin/env node
/** i18n 一致性门禁：禁止重复 key，且源码字面量中文 t()/tCtx() 必须存在于字典。 */
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { srcRoot, walkFiles } from './lib/source-scan.mjs';

const dictDir = join(srcRoot, 'i18n', 'en');
const entryRe = /^\s*'((?:[^'\\]|\\.)*)'\s*:/;
const keyOwner = new Map(), errors = [];

const dictFiles = readdirSync(dictDir).filter((f) => f.endsWith('.ts') && f !== 'index.ts').map((f) => ({ owner: f, path: join(dictDir, f) }));
if (existsSync(join(srcRoot, 'edition-ee', 'i18n.ts'))) dictFiles.push({ owner: 'edition-ee/i18n.ts', path: join(srcRoot, 'edition-ee', 'i18n.ts') });
const eeDir = join(srcRoot, 'edition-ee', 'i18n');
if (existsSync(eeDir)) dictFiles.push(...readdirSync(eeDir).filter((f) => f.endsWith('.ts') && f !== 'index.ts').map((f) => ({ owner: `edition-ee/i18n/${f}`, path: join(eeDir, f) })));

for (const { owner, path } of dictFiles) {
  readFileSync(path, 'utf-8').split('\n').forEach((ln, i) => {
    const m = entryRe.exec(ln);
    if (!m) return;
    const key = m[1].replace(/\\'/g, "'");
    if (keyOwner.has(key)) errors.push(`duplicate key '${key}' in ${owner}:${i + 1} (already in ${keyOwner.get(key)})`);
    else keyOwner.set(key, `${owner}:${i + 1}`);
  });
}

const tCall = /\bt\(\s*'((?:[^'\\]|\\.)*)'/g, tCtxCall = /\btCtx\(\s*'((?:[^'\\]|\\.)*)'\s*,\s*'((?:[^'\\]|\\.)*)'/g;
const hasCjk = (s) => /[\u4e00-\u9fff]/.test(s);
for (const p of walkFiles(srcRoot, (n) => /\.(ts|tsx)$/.test(n), { skipDirs: new Set(['i18n', 'node_modules']) })) {
  const src = readFileSync(p, 'utf-8'), rel = p.slice(srcRoot.length + 1);
  for (const m of src.matchAll(tCall)) {
    const key = m[1].replace(/\\'/g, "'");
    if (hasCjk(key) && !keyOwner.has(key)) errors.push(`missing dict entry for t('${key}') in ${rel}`);
  }
  for (const m of src.matchAll(tCtxCall)) {
    const [, ctx, text] = m;
    if (hasCjk(text) && !keyOwner.has(`${text}#${ctx}`) && !keyOwner.has(text)) errors.push(`missing dict entry for tCtx('${ctx}', '${text}') in ${rel}`);
  }
}

if (errors.length) { console.error(`i18n check failed (${errors.length}):\n` + errors.map((e) => '  ' + e).join('\n')); process.exit(1); }
console.log(`i18n check OK: ${keyOwner.size} keys, no duplicates, all literal t() keys covered`);
