#!/usr/bin/env node
/** 深色模式门禁（棘轮）：用法 node scripts/check-dark-mode.mjs [--list|--update] */
import { readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { ceOverlaySrc, frontendRoot, readBaseline, repoRoot, scriptDir, srcRoot, toPosix, walkFiles, writeSortedBaseline } from './lib/source-scan.mjs';

const baselinePath = join(scriptDir, 'dark-mode-baseline.json');
const desktopShellRoots = [join(repoRoot, 'desktop', 'shared'), join(repoRoot, 'desktop', 'src', 'main')];
const args = process.argv.slice(2), UPDATE = args.includes('--update'), LIST = args.includes('--list');
const ALLOWED_FILES = new Set(['src/styles/variables.css', 'src/styles/code-highlight.css', 'src/theme.ts']);

const NAMED_COLORS = /\b(white|black|whitesmoke|snow|ivory|floralwhite|ghostwhite|gainsboro|lightgray|lightgrey|silver|darkgray|darkgrey|dimgray|dimgrey|gray|grey)\b/i;
const HEX = /#[0-9a-fA-F]{3,8}\b/, FUNC_COLOR = /\b(rgba?|hsla?|hwb|lab|lch|oklab|oklch)\s*\(/i;
const COLOR_PROPS = /^(color|background|background-color|background-image|border|border-(top|right|bottom|left)?-?color|border(-(top|right|bottom|left))?|outline|outline-color|box-shadow|text-shadow|fill|stroke|caret-color|accent-color|text-decoration-color|column-rule-color|text-emphasis-color|scrollbar-color|filter|backdrop-filter|stop-color|flood-color|lighting-color)$/;
const JS_COLOR_PROPS = new Set([
  'color', 'background', 'backgroundColor', 'backgroundImage', 'border', 'borderColor',
  'borderTop', 'borderRight', 'borderBottom', 'borderLeft', 'borderTopColor',
  'borderRightColor', 'borderBottomColor', 'borderLeftColor', 'outline', 'outlineColor',
  'boxShadow', 'textShadow', 'fill', 'stroke', 'caretColor', 'accentColor',
  'textDecorationColor', 'columnRuleColor', 'scrollbarColor', 'filter', 'backdropFilter',
  'stopColor', 'floodColor', 'lightingColor',
]);
const RULE_SPECS = {
  CSS_LITERAL: { id: 'css-literal-color', fix: '颜色改用令牌 var(--color-*)；半透明面用\n                           color-mix(in srgb, var(--color-bg-container) 60%, transparent)' },
  CSS_VAR_DEF: { id: 'css-var-literal-color', fix: '自定义属性的值本身也要引令牌，别把 #fff 藏进 --jx-xxx' },
  JS_INLINE: { id: 'js-inline-color', fix: '内联 style 改 var(--color-*)，或把样式挪进 CSS 类' },
  VAR_FALLBACK: { id: 'undefined-var-fallback', fix: 'var(--x, #fff) 的兜底永远生效；补上 --x 定义或直接引已有令牌' },
  MEDIA_SCHEME: { id: 'prefers-color-scheme', fix: "深色覆盖统一写 :root[data-theme='dark'] 选择器，别用媒体查询\n                           （媒体查询会和手动 light/dark 三档打架）" },
};
const RULES = Object.fromEntries(Object.entries(RULE_SPECS).map(([k, v]) => [k, v.id]));
const FIX_HINTS = Object.values(RULE_SPECS);
const RULE_ID_WIDTH = Math.max(...FIX_HINTS.map((r) => r.id.length));

const findings = [];
const report = (rule, file, line, snippet) => findings.push({ rule, file, line, snippet: snippet.replace(/\s+/g, ' ').trim().slice(0, 160) });

const sources = new Map();
const embeddedCssFiles = new Set();
const collect = (root, relTo) => {
  for (const p of walkFiles(root, (n) => !n.startsWith('.') && /\.(css|ts|tsx)$/.test(n))) {
    sources.set(toPosix(relative(relTo, p)), readFileSync(p, 'utf-8'));
  }
};
collect(srcRoot, frontendRoot);
collect(ceOverlaySrc, repoRoot);

function blankNonCss(raw) {
  const keep = new Array(raw.length).fill(false);
  for (const m of raw.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)) {
    for (let i = m.index + m[0].indexOf('>') + 1; i < m.index + m[0].length - 8; i++) keep[i] = true;
  }
  let out = '';
  for (let i = 0; i < raw.length; i++) out += keep[i] || raw[i] === '\n' ? raw[i] : ' ';
  return out;
}
for (const root of desktopShellRoots) {
  for (const p of walkFiles(root, (n) => !n.startsWith('.') && /\.(css|html|ts)$/.test(n))) {
    const rel = toPosix(relative(repoRoot, p));
    if (p.endsWith('.css')) sources.set(rel, readFileSync(p, 'utf-8'));
    else {
      const blanked = blankNonCss(readFileSync(p, 'utf-8'));
      if (blanked.trim()) { sources.set(rel, blanked); embeddedCssFiles.add(rel); }
    }
  }
}

const definedVars = new Set();
for (const src of sources.values()) {
  for (const m of src.matchAll(/(--[A-Za-z0-9_-]+)\s*:/g)) definedVars.add(m[1]);
  for (const m of src.matchAll(/setProperty\(\s*['"`](--[A-Za-z0-9_-]+)/g)) definedVars.add(m[1]);
}
const hasColorLiteral = (value) => {
  const v = value
    .replace(/var\(\s*(--[A-Za-z0-9_-]+)\s*,([^()]*(?:\([^()]*\)[^()]*)*)\)/g, (whole, name) => (definedVars.has(name) ? ' ' : whole))
    .replace(/--[A-Za-z0-9_-]+/g, '');
  return HEX.test(v) || FUNC_COLOR.test(v) || NAMED_COLORS.test(v);
};

const COMMENT_LINE = /^\s*(\/\*|\*|\/\/)|\*\/\s*$/;
const regionCache = new WeakMap();
function exempt(lines, idx) {
  let flags = regionCache.get(lines);
  if (!flags) {
    flags = new Array(lines.length).fill(false);
    let open = false;
    lines.forEach((ln, i) => { if (/dark-ok-begin/.test(ln)) open = true; flags[i] = open; if (/dark-ok-end/.test(ln)) open = false; });
    regionCache.set(lines, flags);
  }
  if (flags[idx] || /dark-ok/.test(lines[idx] || '')) return true;
  for (let i = idx - 1; i >= 0 && idx - i <= 8; i--) {
    const ln = lines[i] || '';
    if (/dark-ok/.test(ln)) return true;
    if (!COMMENT_LINE.test(ln) && ln.trim() !== '') return false;
  }
  return false;
}

const lineOf = (text, idx) => text.slice(0, idx).split('\n').length;
function scanVarFallback(text, lines, file) {
  for (const m of text.matchAll(/var\(\s*(--[A-Za-z0-9_-]+)\s*,([^()]*(?:\([^()]*\)[^()]*)*)\)/g)) {
    if (definedVars.has(m[1]) || !hasColorLiteral(m[2])) continue;
    const line = lineOf(text, m.index);
    if (!exempt(lines, line - 1)) report(RULES.VAR_FALLBACK, file, line, m[0]);
  }
}

function scanCss(file, raw) {
  const lines = raw.split('\n');
  const text = raw.replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, ' '));
  for (const m of text.matchAll(/@media[^{]*prefers-color-scheme/g)) {
    const line = lineOf(text, m.index);
    if (!exempt(lines, line - 1)) report(RULES.MEDIA_SCHEME, file, line, m[0]);
  }
  scanVarFallback(text, lines, file);
  if (ALLOWED_FILES.has(file)) return;
  const selStack = [];
  let buf = '', declStart = 0;
  const flushDecl = () => {
    const decl = buf.trim(), startIdx = declStart;
    buf = '';
    const ci = decl.indexOf(':');
    if (ci < 0) return;
    const prop = decl.slice(0, ci).trim().toLowerCase(), value = decl.slice(ci + 1), isVarDef = prop.startsWith('--');
    if ((!isVarDef && !COLOR_PROPS.test(prop)) || !hasColorLiteral(value) || selStack.some((s) => /\[data-theme/.test(s))) return;
    const line = lineOf(text, startIdx);
    if (!exempt(lines, line - 1)) report(isVarDef ? RULES.CSS_VAR_DEF : RULES.CSS_LITERAL, file, line, decl);
  };
  for (let pos = 0; pos < text.length; pos++) {
    const ch = text[pos];
    if (!buf.trim() && !/\s/.test(ch)) declStart = pos;
    if (ch === '{') { selStack.push(buf.trim()); buf = ''; }
    else if (ch === '}') { flushDecl(); selStack.pop(); }
    else if (ch === ';') { if (selStack.length > 0) flushDecl(); else buf = ''; }
    else buf += ch;
  }
}

function readValue(src, start) {
  let i = start, depth = 0, quote = '';
  for (; i < src.length; i++) {
    const c = src[i];
    if (quote) { if (c === '\\') { i++; continue; } if (c === quote) quote = ''; continue; }
    if (c === '"' || c === "'" || c === '`') { quote = c; continue; }
    if ('([{'.includes(c)) { depth++; continue; }
    if (')]}'.includes(c)) { if (depth === 0) break; depth--; continue; }
    if (c === ',' && depth === 0) break;
    if (c === '\n' && depth === 0 && /[,;}]\s*$/.test(src.slice(start, i))) break;
  }
  return src.slice(start, i);
}

function scanJs(file, raw) {
  if (ALLOWED_FILES.has(file)) return;
  const lines = raw.split('\n');
  const text = raw
    .replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, ' '))
    .replace(/(^|[^:'"`\\])\/\/[^\n]*/g, (m, p1) => p1 + ' '.repeat(m.length - p1.length));
  scanVarFallback(text, lines, file);
  for (const m of text.matchAll(/(?:^|[{,(\s])([A-Za-z]+)\s*:/g)) {
    if (!JS_COLOR_PROPS.has(m[1])) continue;
    const value = readValue(text, m.index + m[0].length);
    if (!hasColorLiteral(value)) continue;
    const line = lineOf(text, m.index);
    if (!exempt(lines, line - 1)) report(RULES.JS_INLINE, file, line, `${m[1]}:${value}`);
  }
  for (const m of text.matchAll(/\b(fill|stroke|stopColor|color|bgColor)\s*=\s*(["'])([^"']*)\2/g)) {
    if (!hasColorLiteral(m[3])) continue;
    const line = lineOf(text, m.index);
    if (!exempt(lines, line - 1)) report(RULES.JS_INLINE, file, line, m[0]);
  }
}

for (const [file, raw] of sources) {
  if (file.endsWith('.css') || embeddedCssFiles.has(file)) scanCss(file, raw);
  else scanJs(file, raw);
}

const current = {};
for (const f of findings) { (current[f.file] ||= {}); current[f.file][f.rule] = (current[f.file][f.rule] || 0) + 1; }
if (UPDATE) {
  const sorted = writeSortedBaseline(baselinePath, current);
  console.log(`[check-dark-mode] 基线已更新：${Object.keys(sorted).length} 个文件 / ${findings.length} 处存量`);
  process.exit(0);
}
const baseline = readBaseline(baselinePath);
if (LIST) {
  for (const f of findings.sort((a, b) => a.file.localeCompare(b.file) || a.line - b.line)) console.log(`${f.file}:${f.line}  [${f.rule}]  ${f.snippet}`);
  console.log(`\n合计 ${findings.length} 处`);
}

const buckets = new Map();
for (const src of [current, baseline]) {
  for (const [file, rules] of Object.entries(src)) {
    const set = buckets.get(file) ?? new Set();
    for (const rule of Object.keys(rules)) set.add(rule);
    buckets.set(file, set);
  }
}
const regressions = [];
let improved = 0;
for (const [file, rules] of buckets) {
  for (const rule of rules) {
    const count = current[file]?.[rule] || 0, allowed = baseline[file]?.[rule] || 0;
    if (count > allowed) regressions.push({ file, rule, count, allowed });
    else if (count < allowed) improved += allowed - count;
  }
}
if (regressions.length) {
  console.error('\n[check-dark-mode] 深色模式门禁未通过——下列位置绕过了颜色令牌：\n');
  for (const r of regressions) {
    console.error(`  ${r.file}  [${r.rule}]  ${r.count} 处（基线允许 ${r.allowed} 处）`);
    for (const f of findings.filter((x) => x.file === r.file && x.rule === r.rule).slice(0, 12)) console.error(`      ${f.file}:${f.line}  ${f.snippet}`);
  }
  const hints = FIX_HINTS.map((r) => `  ${r.id.padEnd(RULE_ID_WIDTH)} → ${r.fix}`).join('\n');
  console.error(`\n修法（按盲区分类）：\n${hints}\n确实需要写死颜色（暗色代码台、品牌插画、成对主题对象）→ 该行加 dark-ok: 原因 豁免；\n整段模板用 dark-ok-begin / dark-ok-end 包起来。\n明细：npm run check:dark -- --list\n`);
  process.exit(1);
}
console.log(improved > 0
  ? `[check-dark-mode] 通过（存量比基线少 ${improved} 处，可跑 npm run check:dark -- --update 收紧基线）`
  : `[check-dark-mode] 通过（存量 ${findings.length} 处，全部在基线内）`);
