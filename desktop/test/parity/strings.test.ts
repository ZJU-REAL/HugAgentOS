// Every user-visible string of the 1.0.5 desktop shell (strings.baseline.json) must exist verbatim in this shell.
//   target 'strings'   → desktop/src/main/strings/*.ts (checked per owning area)
//   target 'shared'    → desktop/shared/** (served verbatim by both shells)
//   target 'installer' → desktop/build/nsis/** (installer hooks + uninstall-cleanup.ps1)
//   target 'plist'     → desktop/build/macos/** or electron-builder.config.cjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { DEFAULT_BRAND_NAME } from '../../src/main/config/brand.ts';
import { baseline, Corpus, desktopDir, filesUnder, flattenStrings, type BaselineString } from './helpers.ts';

const { strings } = baseline<{ strings: BaselineString[] }>('strings.baseline.json');
const stringsDir = join(desktopDir, 'src', 'main', 'strings');

/**
 * Baseline strings with no counterpart in this shell, by exact baseline text. Each names why the code path
 * does not exist in the Node implementation; nothing here may be a message the Electron shell can
 * still produce. Entries must stay in the baseline (checked below) so the list cannot go stale.
 */
const NO_ELECTRON_COUNTERPART: Record<string, string> = {
  // The Windows job object lives in the native module (desktop/native/src/job.rs); its text
  // surfaces from there as the Error message; strings/ only holds TypeScript-side text.
  '创建进程作业对象失败：{}': 'emitted by desktop/native/src/job.rs',
  '配置进程作业对象失败：{}': 'emitted by desktop/native/src/job.rs',
  '结束进程作业失败：{}': 'emitted by desktop/native/src/job.rs',
  '本机服务进程加入作业对象失败：{}': 'emitted by desktop/native/src/job.rs',
  // Serialization / path operations that cannot fail for these inputs in Node.
  '序列化本机版本状态失败：{}': 'JSON.stringify of a plain state object cannot fail',
  '序列化数据备份清单失败：{}': 'JSON.stringify of a plain manifest cannot fail',
  '本机版本状态路径无父目录': 'path.dirname always returns a parent',
  '运行时下载路径无效': 'path.dirname always returns a parent',
  '运行时目录无效': 'path.dirname always returns a parent',
  '序列化失败: {}': 'JSON.stringify of a plain server.json object cannot fail',
  // The one-time move of <root>/data to ~/.hugagent: every client since 0.5.185 has done it.
  '目标目录没有父目录：{}': 'the data-directory migration is gone',
  '移除空目录 {} 失败：{}': 'the data-directory migration is gone',
  '无法把 {} 移到 {}：{}': 'the data-directory migration is gone',
  '初始化更新器失败：{}': 'the updater is plain fetch; there is nothing to initialize',
  '缺少自检输出管道': 'spawn always provides the output pipes',
  // Archive steps that node-tar / extract-zip do not expose separately.
  '恢复服务文件权限失败：{}': 'extract-zip creates each file with its mode; there is no separate chmod step',
  '读取运行时路径失败：{}': 'node-tar always decodes entry paths, so non-UTF-8 names cannot fail here',
  '读取运行时符号链接失败：{}': 'node-tar always provides linkpath; an empty one is reported as 运行时符号链接缺少目标',
  '读取数据条目失败：{}': 'readdirSync returns all names at once; there is no per-entry iterator error',
  // Task, lock and child-process failures that have no Node equivalent.
  '运行时下载任务异常退出：{}': 'the download is an awaited promise; there is no background task to fail',
  '本机服务安装任务异常退出：{}': 'the install is an awaited promise; there is no background task to fail',
  '校验运行时下载失败：{}': 'the hash runs in-process; hash errors keep their own text',
  '初始化下载客户端失败：{}': 'node:http/https need no client construction',
  '服务进程锁异常': 'JavaScript has no lock to poison',
  '检查服务进程失败：{}': 'the exit is observed through the child exit event',
  '回收本机服务失败：{}': 'Node reaps the child itself',
  '等待本机服务退出失败：{}': 'Node reaps the child itself; there is no separate wait step',
  // Windows stale-server handling replaced by the native process scan + taskkill.
  '本机服务 PID 文件已损坏': 'stale servers are found by process scan, server.pid is only written, never trusted',
  '检查已运行的本机服务失败（退出码 {}）': 'PowerShell CIM scan exit code; the native scan has no child process',
  '无法解析本机服务进程号：{}': 'PowerShell CIM scan output parsing; the native scan returns numbers',
  '无法回收本机服务进程树：{}': 'stop_process_tree had no caller in the 1.0.5 shell (stop_recorded_process_tree is kept)',
  '回收本机服务进程树失败（退出码 {}）': 'stop_process_tree had no caller in the 1.0.5 shell (stop_recorded_process_tree is kept)',
};

async function stringsCorpus(): Promise<Corpus> {
  const corpus = new Corpus();
  for (const file of filesUnder(stringsDir, (p) => p.endsWith('.ts'))) {
    corpus.add(readFileSync(file, 'utf8'));
    for (const value of flattenStrings(await import(pathToFileURL(file).href))) corpus.add(value);
  }
  // Brand defaults (e.g. the default tagline) live with the brand constants in config/brand.ts.
  corpus.add(readFileSync(join(desktopDir, 'src', 'main', 'config', 'brand.ts'), 'utf8'));
  return corpus;
}

function missing(list: BaselineString[], corpus: Corpus, allowed: Record<string, string> = {}): string[] {
  return list
    .filter((s) => !(s.text in allowed))
    .filter((s) => !s.fragments.every((fragment) => corpus.covers(fragment)))
    .map((s) => `${JSON.stringify(s.text)}  (${s.area ?? s.kind})`);
}

test('baseline is not empty and covers every source kind', () => {
  const kinds = new Set(strings.map((s) => s.kind));
  for (const kind of ['rust', 'rust-format', 'shared', 'nsis', 'nsis-switch', 'powershell', 'info-plist']) {
    assert.ok(kinds.has(kind), `no ${kind} strings in strings.baseline.json`);
  }
  assert.ok(strings.length > 300, `only ${strings.length} strings extracted`);
});

test('Electron strings/ cover every 1.0.5 user-visible string, verbatim', async (t) => {
  const corpus = await stringsCorpus();
  const byArea = new Map<string, BaselineString[]>();
  for (const s of strings.filter((x) => x.target === 'strings')) {
    const area = s.area ?? 'ui';
    byArea.set(area, [...(byArea.get(area) ?? []), s]);
  }
  for (const [area, list] of [...byArea].sort()) {
    await t.test(`${area}.ts (${list.length} strings)`, () => {
      const gaps = missing(list, corpus, NO_ELECTRON_COUNTERPART);
      assert.deepEqual(gaps, [], `${gaps.length} baseline strings are missing from src/main/strings/:\n${gaps.join('\n')}`);
    });
  }
});

test('every NO_ELECTRON_COUNTERPART entry is still a baseline string', () => {
  const texts = new Set(strings.filter((x) => x.target === 'strings').map((x) => x.text));
  const stale = Object.keys(NO_ELECTRON_COUNTERPART).filter((text) => !texts.has(text));
  assert.deepEqual(stale, [], 'allowlisted strings no longer in strings.baseline.json; remove them');
});

test('desktop/shared still carries every shell-page, chrome and update-progress string', () => {
  const corpus = new Corpus();
  // Shell pages name the product through a placeholder; the default build renders the 1.0.5 text.
  for (const file of filesUnder(join(desktopDir, 'shared'))) {
    corpus.add(readFileSync(file, 'utf8').replaceAll('__PRODUCT_NAME__', `${DEFAULT_BRAND_NAME}OS`).replaceAll('__BRAND_NAME__', DEFAULT_BRAND_NAME));
  }
  const gaps = missing(strings.filter((s) => s.target === 'shared'), corpus);
  assert.deepEqual(gaps, [], `desktop/shared lost strings:\n${gaps.join('\n')}`);
});

test('installer (NSIS hooks, uninstall cleanup, silent switches) keeps every string', () => {
  const nsisDir = join(desktopDir, 'build', 'nsis');
  assert.ok(existsSync(nsisDir), 'desktop/build/nsis is missing');
  const corpus = new Corpus();
  for (const file of filesUnder(nsisDir)) corpus.add(readFileSync(file, 'utf8'));
  const gaps = missing(strings.filter((s) => s.target === 'installer'), corpus);
  assert.deepEqual(gaps, [], `installer strings missing from build/nsis:\n${gaps.join('\n')}`);
});

test('macOS Info.plist usage descriptions are unchanged', () => {
  const sources = [
    ...filesUnder(join(desktopDir, 'build', 'macos')),
    join(desktopDir, 'electron-builder.config.cjs'),
  ];
  const corpus = new Corpus();
  for (const file of sources) corpus.add(readFileSync(file, 'utf8'));
  const gaps = missing(strings.filter((s) => s.target === 'plist'), corpus);
  assert.deepEqual(gaps, [], `Info.plist strings missing:\n${gaps.join('\n')}`);
});
