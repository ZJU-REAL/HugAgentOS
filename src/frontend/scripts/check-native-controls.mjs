#!/usr/bin/env node
/** 原生控件门禁（workbench-host-ui 严格 + unstyled-native-control 棘轮）。用法：node scripts/check-native-controls.mjs [--list|--update] */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { readBaseline, scanSrcAndCe, scriptDir, stripComments, writeSortedBaseline } from './lib/source-scan.mjs';

const baselinePath = join(scriptDir, 'native-controls-baseline.json');
const args = process.argv.slice(2);
const UPDATE = args.includes('--update'), LIST = args.includes('--list');
const TAG = /<(button|input|select|textarea)\b/g;

function openingTag(text, start) {
  let depth = 0, quote = '';
  for (let i = start + 1; i < text.length; i++) {
    const c = text[i];
    if (quote) { if (c === quote && text[i - 1] !== '\\') quote = ''; continue; }
    if (c === '"' || c === "'" || c === '`') { quote = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') depth--;
    else if (c === '>' && depth === 0) return text.slice(start, i + 1);
  }
  return text.slice(start);
}

const findings = [];
for (const { file, label } of scanSrcAndCe((n) => n.endsWith('.tsx'))) {
  const raw = readFileSync(file, 'utf8'), lines = raw.split('\n'), text = stripComments(raw);
  for (const match of text.matchAll(TAG)) {
    const line = text.slice(0, match.index).split('\n').length - 1;
    if (/raw-ok:\s*\S/.test(lines[line] ?? '') || (line > 0 && /raw-ok:\s*\S/.test(lines[line - 1] ?? ''))) continue;
    const tag = openingTag(text, match.index);
    if (/\btype=["'](hidden|file)["']/.test(tag)) continue;
    const inWorkbench = label.startsWith('src/workbench/') && !label.startsWith('src/workbench/ui/');
    if (inWorkbench) findings.push({ rule: 'workbench-host-ui', file: label, line: line + 1, snippet: tag });
    else if (!/\bclassName=/.test(tag)) findings.push({ rule: 'unstyled-native-control', file: label, line: line + 1, snippet: tag });
  }
}

const strict = findings.filter((f) => f.rule === 'workbench-host-ui');
const ratchet = findings.filter((f) => f.rule === 'unstyled-native-control');
const counts = {};
for (const f of ratchet) counts[f.file] = (counts[f.file] || 0) + 1;
const show = (f) => `  ${f.file}:${f.line}  [${f.rule}]  ${f.snippet.replace(/\s+/g, ' ').slice(0, 120)}`;

if (UPDATE) {
  const sorted = writeSortedBaseline(baselinePath, counts);
  console.log(`native-controls 基线已更新：${ratchet.length} 处 / ${Object.keys(sorted).length} 个文件`);
  if (strict.length) { console.error(strict.map(show).join('\n')); process.exit(1); }
  process.exit(0);
}

const baseline = readBaseline(baselinePath);
const regressions = Object.entries(counts).filter(([file, n]) => n > (baseline[file] || 0));
const shrunk = Object.entries(baseline).filter(([file, n]) => (counts[file] || 0) < n);
if (LIST) console.log(findings.map(show).join('\n') || '  （无）');

let failed = false;
if (strict.length) {
  failed = true;
  console.error(`\n✗ workbench-host-ui：src/workbench 里有 ${strict.length} 处原生控件。\n${strict.map(show).join('\n')}\n  修法：改用 src/workbench/ui 的 HostButton / HostInput / HostSelect / HostCheckbox / HostNotice …`);
}
if (regressions.length) {
  failed = true;
  console.error('\n✗ unstyled-native-control：以下文件新增了不带 className 的原生控件（超出基线）：');
  for (const [file, n] of regressions) {
    console.error(`  ${file}: ${n}（基线 ${baseline[file] || 0}）`);
    for (const f of ratchet.filter((x) => x.file === file)) console.error('  ' + show(f));
  }
  console.error('  修法：用 antd 组件，或给原生控件一个有样式的 className；确属例外写 raw-ok: 原因。');
}
if (failed) process.exit(1);
console.log(`native-controls OK：workbench 0 处，其余 ${ratchet.length} 处（基线内）${shrunk.length ? `；有 ${shrunk.length} 个文件已低于基线，可跑 --update 收紧` : ''}`);
