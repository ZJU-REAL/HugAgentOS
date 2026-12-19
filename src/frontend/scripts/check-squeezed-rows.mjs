#!/usr/bin/env node
/** 按钮组挤压门禁（rigid-button-group）。用法：node scripts/check-squeezed-rows.mjs [--list] */
import { readFileSync } from 'node:fs';
import { scanSrcAndCe } from './lib/source-scan.mjs';

const GROUP = /\.[\w-]*(?:actions?|Actions?|btns|Btns|buttons|Buttons|controls?|Controls?)(?=$|[:[>+~])/;
const RIGID = /(?:^|;)\s*(?:flex\s*:\s*none|flex-shrink\s*:\s*0|flex\s*:\s*0\s+0)\b/;
const WRAPS = /(?:^|;)\s*flex-wrap\s*:\s*wrap/;
const findings = [];

for (const { file, rel, prefix } of scanSrcAndCe((n) => n.endsWith('.css'))) {
  const raw = readFileSync(file, 'utf8');
  for (const match of raw.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
    const [, head, body] = match;
    const selectors = head.replace(/\/\*[\s\S]*?\*\//g, ' ').trim();
    if (!selectors || selectors.startsWith('@') || /layout-ok:\s*\S/.test(head + body)) continue;
    const decls = body.replace(/\/\*[\s\S]*?\*\//g, ' ');
    if (!RIGID.test(decls) || WRAPS.test(decls)) continue;
    const groups = selectors.split(',').map((s) => s.trim()).filter((s) => GROUP.test(s.split(/\s+/).pop() || ''));
    if (!groups.length) continue;
    const line = raw.slice(0, match.index + head.length).split('\n').length;
    findings.push(`  ${prefix}${rel}:${line}  ${groups.join(', ')}`);
  }
}

if (process.argv.includes('--list')) console.log(findings.join('\n') || '  （无）');
if (findings.length) {
  console.error('\n✗ rigid-button-group：按钮组不收缩也不换行，窄容器里旁边的文案会被挤成每行一两个字：');
  console.error(findings.join('\n'));
  console.error('  修法见 .claude/skills/hugagent-frontend-dev/SKILL.md §7.5（参照 styles/tool.css 的 .jx-confirmBar）；');
  console.error('  纯图标按钮组、所在行本身会换行或容器恒宽：在规则里写注释 layout-ok: 原因。');
  process.exit(1);
}
console.log('squeezed-rows OK：0 处');
