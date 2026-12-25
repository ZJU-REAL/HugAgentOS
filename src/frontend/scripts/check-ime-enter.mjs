#!/usr/bin/env node
/** IME 回车门禁：输入法判断统一收敛到 utils/ime.ts。用法：node scripts/check-ime-enter.mjs */
import { readFileSync } from 'node:fs';
import { scanSrcAndCe } from './lib/source-scan.mjs';

const AD_HOC = /\.isComposing\b|keyCode\s*={2,3}\s*229\b/;
const findings = [];
for (const { file, rel, prefix } of scanSrcAndCe((n) => /\.(ts|tsx)$/.test(n) && !/\.test\.tsx?$/.test(n))) {
  if (rel === 'utils/ime.ts') continue;
  readFileSync(file, 'utf8').split('\n').forEach((line, i) => {
    if (AD_HOC.test(line) && !line.includes('ime-ok:')) findings.push(`${prefix}${rel}:${i + 1}: ${line.trim()}`);
  });
}
if (findings.length) {
  console.error('IME 回车门禁失败：输入法判断只在 utils/ime.ts 里做（见文件头注释）。');
  for (const f of findings) console.error('  ' + f);
  process.exit(1);
}
console.log('ime-enter OK：0 处');
