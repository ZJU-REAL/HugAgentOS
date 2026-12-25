// Payload 深路径门禁：Windows MAX_PATH=260。
//
// 据本机安装最长落地前缀给包内相对路径设 165 字符预算。
// 曾实际炸过：yida 技能 141 字符深路径 + 32 位暂存名 = 恰好 260。
import { execFileSync } from 'node:child_process';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import assert from 'node:assert/strict';

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const BUDGET = 165;

test(`payload 相对路径不超过 ${BUDGET} 字符（Windows MAX_PATH 余量）`, () => {
  // 只查 payload 里的后端子树；payload 保留 src/backend/... 层级，直接按仓库相对路径计。
  const out = execFileSync('git', ['ls-files', '-z', 'src/backend/'], { cwd: REPO_ROOT, maxBuffer: 64 * 1024 * 1024 });
  const offenders = out.toString('utf8').split('\0')
    .filter((f) => f.length > BUDGET)
    .sort((a, b) => b.length - a.length);
  assert.deepEqual(
    offenders.map((f) => `${f.length} ${f}`),
    [],
    `以下文件路径超过 ${BUDGET} 字符预算，Windows 安装可能触顶 MAX_PATH：\n` + offenders.join('\n'),
  );
});
