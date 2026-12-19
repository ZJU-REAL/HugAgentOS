#!/usr/bin/env node
/** 动效降级门禁：每条关键帧须二选一（reduced-motion 同名定格版 或 motion-keep: 理由）。用法：node scripts/check-loading-motion.mjs [--list] */
import { readFileSync } from 'node:fs';
import { relative } from 'node:path';
import { ceOverlaySrc, frontendRoot, srcRoot, walkFiles } from './lib/source-scan.mjs';

const skip = new Set(['node_modules', 'dist']);
const files = [...walkFiles(srcRoot, (n) => n.endsWith('.css'), { skipDirs: skip }), ...walkFiles(ceOverlaySrc, (n) => n.endsWith('.css'), { skipDirs: skip })];
const frames = new Map();
const get = (name, file) => (frames.has(name) ? frames.get(name) : frames.set(name, { file, defined: false, stilled: false, keptBy: [] }).get(name));

for (const file of files) {
  const lines = readFileSync(file, 'utf8').split('\n'), rel = relative(frontendRoot, file);
  let mediaDepth = 0, depth = 0, inReduceMedia = false;
  for (const line of lines) {
    const opens = (line.match(/\{/g) || []).length, closes = (line.match(/\}/g) || []).length;
    if (/@media[^{]*prefers-reduced-motion[^{]*reduce/.test(line)) { inReduceMedia = true; mediaDepth = depth; }
    const kf = line.match(/@keyframes\s+([A-Za-z0-9_-]+)/);
    if (kf) { const e = get(kf[1], rel); if (inReduceMedia) e.stilled = true; else { e.defined = true; e.file = rel; } }
    depth += opens - closes;
    if (inReduceMedia && depth <= mediaDepth) inReduceMedia = false;
  }
  let start = 0, body = [];
  depth = 0;
  lines.forEach((line, i) => {
    const opens = (line.match(/\{/g) || []).length, closes = (line.match(/\}/g) || []).length;
    if (depth === 0 && opens) { start = i; body = [line]; } else if (depth > 0) body.push(line);
    depth += opens - closes;
    if (depth === 0 && body.length) {
      const inner = body.join('\n');
      if (/motion-keep:/.test(lines.slice(Math.max(0, start - 4), start).join('\n') + inner)) {
        for (const m of inner.matchAll(/animation(?:-name)?\s*:\s*([A-Za-z0-9_-]+)/g)) {
          if (!['none', 'inherit', 'initial'].includes(m[1])) get(m[1], rel).keptBy.push(`${rel}:${start + 1}`);
        }
      }
      body = [];
    }
  });
}

const undecided = [], conflicting = [];
for (const [name, info] of frames) {
  if (!info.defined) continue;
  const kept = info.keptBy.length > 0;
  if (!info.stilled && !kept) undecided.push([name, info]);
  else if (info.stilled && kept) conflicting.push([name, info]);
}

if (process.argv.includes('--list')) {
  for (const [name, info] of [...frames.entries()].sort((a, b) => a[0].localeCompare(b[0]))) {
    if (!info.defined) continue;
    const stance = info.stilled && info.keptBy.length ? 'CONFLICT' : info.keptBy.length ? `keep (${info.keptBy.join(', ')})` : info.stilled ? 'still (reduced-motion)' : 'UNDECIDED';
    console.log(`${name.padEnd(28)} ${stance.padEnd(32)} ${info.file}`);
  }
}

let failed = false;
if (undecided.length) {
  failed = true;
  console.error('\n[check-loading-motion] 以下 @keyframes 未声明减弱动画时的立场：');
  for (const [name, info] of undecided) console.error(`  ${info.file}  @keyframes ${name}`);
  console.error('\n  · 装饰性动效 → 在同文件 @media (prefers-reduced-motion: reduce) 里补同名定格 @keyframes');
  console.error('  · 加载 / 运行指示器 → 在使用它的规则上写注释 /* motion-keep: 理由 */\n');
}
if (conflicting.length) {
  failed = true;
  console.error('\n[check-loading-motion] 以下 @keyframes 同时被 motion-keep 保留又被 reduced-motion 定格（冲突）：');
  for (const [name, info] of conflicting) console.error(`  ${info.file}  @keyframes ${name}  (motion-keep at ${info.keptBy.join(', ')})`);
  console.error('\n  同一关键帧不能同时承担工作指示与装饰，请拆成两条。\n');
}
if (failed) process.exit(1);
console.log(`[check-loading-motion] 通过（${[...frames.values()].filter((v) => v.defined).length} 条关键帧立场明确）`);
