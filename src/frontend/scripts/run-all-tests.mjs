// Runs every `test:*` script of package.json, several at a time, and reports the failures.
//   node scripts/run-all-tests.mjs             everything that needs no running deployment
//   node scripts/run-all-tests.mjs --unit      without the browser tests
//   node scripts/run-all-tests.mjs --browser   only the browser tests
import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { availableParallelism } from 'node:os';

// These sign in to a deployed stack instead of serving their own fixture.
const NEEDS_DEPLOYMENT = new Set(['test:chat-component-app', 'test:chat-customization', 'test:grapheme-reveal-app']);
const LIMIT_MS = 300_000;

const { scripts } = JSON.parse(await readFile('package.json', 'utf8'));
const usesBrowser = (command) => !/run-ts-test\.mjs|run-kb-asset-test|run-project-instructions-test/.test(command);
const only = process.argv[2];
const names = Object.keys(scripts).filter((name) => name.startsWith('test:')
  && !NEEDS_DEPLOYMENT.has(name)
  && (only === '--unit' ? !usesBrowser(scripts[name]) : only === '--browser' ? usesBrowser(scripts[name]) : true));

const run = (name) => new Promise((done) => {
  let output = '';
  const child = spawn('npm', ['run', '-s', name], { stdio: ['ignore', 'pipe', 'pipe'], detached: true });
  const timer = setTimeout(() => { output += `\ntimed out after ${LIMIT_MS / 1000}s\n`; process.kill(-child.pid, 'SIGKILL'); }, LIMIT_MS);
  child.stdout.on('data', (chunk) => { output += chunk; });
  child.stderr.on('data', (chunk) => { output += chunk; });
  child.on('close', (code) => { clearTimeout(timer); done({ name, ok: code === 0, output }); });
});

const failed = [];
const queue = [...names];
const workers = Math.max(2, Math.min(6, Math.floor(availableParallelism() / 2)));
await Promise.all(Array.from({ length: workers }, async () => {
  for (let name = queue.shift(); name; name = queue.shift()) {
    const result = await run(name);
    console.log(`${result.ok ? 'ok  ' : 'FAIL'} ${name}`);
    if (!result.ok) failed.push(result);
  }
}));
for (const { name, output } of failed) console.log(`\n──── ${name}\n${output.slice(-4000)}`);
console.log(`\n${names.length - failed.length} passed, ${failed.length} failed`);
process.exitCode = failed.length ? 1 : 0;
