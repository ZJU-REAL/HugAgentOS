// Child-process diagnostics and process groups / stale-process handling.
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readFileSync, symlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import type { NativeModule } from '../../../src/main/contracts/index.ts';
import {
  findStaleServerProc, findStaleServerPs, findStaleServerWindows, parsePs, processExists, runDiagnostic,
  serverCommandMatches, spawnPosixGroup, spawnWindowsJob,
} from '../../../src/main/process/index.ts';
import { tempDir } from '../payload/fixtures.ts';

const unix = process.platform !== 'win32';

async function waitUntil(check: () => boolean, ms = 3_000): Promise<boolean> {
  const started = Date.now();
  while (Date.now() - started < ms) {
    if (check()) return true;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  return check();
}

test('diagnostic deadline and output limit', { skip: !unix }, async () => {
  const started = Date.now();
  await assert.rejects(
    runDiagnostic(spawnPosixGroup, 'python3', ['-c', 'import time; time.sleep(60)'], { timeoutMs: 80 }),
    /超时/,
  );
  assert.ok(Date.now() - started < 3_000);
  const error = await runDiagnostic(spawnPosixGroup, 'python3', ['-c', "import sys; sys.stderr.write('x'*1000000); sys.exit(1)"], { timeoutMs: 3_000 })
    .then(() => null, (e: Error) => e);
  assert.ok(error);
  assert.match(error.message, /^离线 Python 自检失败：x+$/);
  assert.ok(Buffer.byteLength(error.message) < 8300);
  await assert.rejects(
    runDiagnostic(spawnPosixGroup, 'python3', ['-c', 'import time; time.sleep(60)'], { timeoutMs: 10_000, isCancelled: () => true }),
    /自检已取消/,
  );
  await runDiagnostic(spawnPosixGroup, 'python3', ['-c', 'pass'], { timeoutMs: 10_000 });
});

test('kill reaps descendants when the leader exits first', { skip: !unix }, async (t) => {
  const dir = tempDir(t, 'group');
  const marker = path.join(dir, 'child.pid');
  const script = `import subprocess,sys,time; code='import signal,os,sys,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); open(sys.argv[1],"w").write(str(os.getpid())); time.sleep(60)'; subprocess.Popen([sys.executable,'-c',code,sys.argv[1]]); time.sleep(60)`;
  const child = spawnPosixGroup('python3', ['-c', script, marker], {});
  assert.ok(await waitUntil(() => existsSync(marker) && readFileSync(marker, 'utf8').length > 0));
  const pid = Number(readFileSync(marker, 'utf8'));
  await child.kill();
  assert.ok(await waitUntil(() => !processExists(pid)), 'TERM-resistant descendant survived its leader');
});

test('an exited leader still takes TERM-ignoring descendants down', { skip: !unix }, async (t) => {
  const dir = tempDir(t, 'exited-leader');
  const marker = path.join(dir, 'descendant.pid');
  const child = spawnPosixGroup('/bin/sh', ['-c', `trap '' TERM; (trap '' TERM; exec sleep 60) & echo $! > '${marker}'; exit 0`], {});
  assert.equal(await child.exited, 0);
  const pid = Number(readFileSync(marker, 'utf8').trim());
  assert.ok(await waitUntil(() => !processExists(pid)), 'descendant survived its exited leader');
  await child.kill();
});

test('exited backend reports its status', { skip: !unix }, async () => {
  const child = spawnPosixGroup('/bin/sh', ['-c', 'exit 3'], {});
  assert.equal(await child.exited, 3);
  await child.kill();
});

test('spawning a missing executable fails synchronously', () => {
  assert.throws(() => spawnPosixGroup('/definitely/missing/python', [], {}), /启动本机服务失败/);
});

test('pipeOutput exposes stdout and stderr', { skip: !unix }, async () => {
  const child = spawnPosixGroup('/bin/sh', ['-c', 'echo out; echo err >&2'], { pipeOutput: true });
  const read = (stream: NodeJS.ReadableStream | null | undefined): Promise<string> =>
    new Promise((resolve) => {
      let text = '';
      stream?.on('data', (chunk) => (text += String(chunk)));
      stream?.on('end', () => resolve(text));
    });
  const [out, err] = await Promise.all([read(child.stdout), read(child.stderr)]);
  assert.deepEqual([out, err], ['out\n', 'err\n']);
});

test('mac stale process match is scoped to this install and port', () => {
  const root = '/Users/test/Library/Application Support/HugAgentOS/local-server';
  assert.ok(serverCommandMatches(`${root}/releases/runtimes/abc/python/bin/python3 ${root}/releases/sources/def/src/backend/cli.py serve --host 127.0.0.1 --port 32101`, root, 32101));
  assert.ok(!serverCommandMatches('/tmp/python /tmp/cli.py serve --host 127.0.0.1 --port 32101', root, 32101));
  assert.ok(!serverCommandMatches(`${root}/releases/runtimes/abc/python/bin/python3 ${root}/releases/sources/def/src/backend/cli.py serve --port 32102`, root, 32101));
});

test('linux stale process match is scoped to this install and port', () => {
  const root = '/home/test/.local/share/hugagent/local-server';
  assert.ok(serverCommandMatches(`${root}/releases/runtimes/abc/python/bin/python3 ${root}/releases/sources/def/src/backend/cli.py serve --host 127.0.0.1 --port 32101`, root, 32101));
  assert.ok(!serverCommandMatches('/tmp/python /tmp/cli.py serve --port 32101', root, 32101));
});

test('ps output parsing and a live ps scan', { skip: process.platform !== 'darwin' }, async (t) => {
  assert.deepEqual(parsePs('  12 /bin/a b\n345 c\n\n'), [{ pid: 12, command: '/bin/a b' }, { pid: 345, command: 'c' }]);
  const dir = tempDir(t, 'ps');
  const child = spawnPosixGroup('/bin/sh', ['-c', `exec -a "${dir}/python3 ${dir}/cli.py serve --port 39999" sleep 30`], {});
  t.after(() => child.kill());
  await new Promise((resolve) => setTimeout(resolve, 200));
  assert.deepEqual(await findStaleServerPs(dir, 39999), [child.pid]);
  assert.deepEqual(await findStaleServerPs(dir, 39998), []);
});

test('proc scan needs the executable inside the install root', { skip: process.platform !== 'linux' }, async () => {
  assert.deepEqual(await findStaleServerProc('/nonexistent-root', 32101), []);
});

test('proc scan matches exe under the root and the server command line, across batches', { skip: !unix }, async (t) => {
  const dir = tempDir(t, 'proc');
  const root = path.join(dir, 'local-server');
  const procRoot = path.join(dir, 'proc');
  mkdirSync(path.join(root, 'bin'), { recursive: true });
  writeFileSync(path.join(root, 'bin', 'python3'), '');
  const serve = (port: number) => ['python3', `${root}/cli.py`, 'serve', '--port', String(port)].join('\0');
  const entry = (pid: number, exe: string, cmdline: string) => {
    mkdirSync(path.join(procRoot, String(pid)), { recursive: true });
    symlinkSync(exe, path.join(procRoot, String(pid), 'exe'));
    writeFileSync(path.join(procRoot, String(pid), 'cmdline'), cmdline);
  };
  // 70 unrelated processes so matches land in several batches.
  for (let pid = 1000; pid < 1070; pid += 1) entry(pid, '/usr/bin/other', 'other');
  entry(2001, path.join(root, 'bin', 'python3'), serve(32101));
  entry(2002, path.join(root, 'bin', 'python3'), serve(32102));
  entry(2003, '/usr/bin/python3', serve(32101));
  entry(process.pid, path.join(root, 'bin', 'python3'), serve(32101));
  mkdirSync(path.join(procRoot, 'self'));
  assert.deepEqual(await findStaleServerProc(root, 32101, procRoot), [2001]);
});

test('windows scan delegates to the native module and drops our own pid', async () => {
  const calls: string[] = [];
  const native = {
    findProcessesByExecutable: (exe: string) => {
      calls.push(exe);
      return [process.pid, 42];
    },
  } as unknown as NativeModule;
  assert.deepEqual(await findStaleServerWindows('C:\\Users\\x\\local-server', native), [42]);
  assert.equal(calls.length, 1);
});

test('windows job spawn assigns, terminates and closes the job', { skip: !unix }, async () => {
  // Exercised with a fake native module: the call order is what the Job Object relies on.
  const log: string[] = [];
  const native = {
    jobCreate: () => (log.push('create'), 7),
    jobAssign: (job: number, pid: number) => log.push(`assign ${job} ${pid > 0}`),
    jobTerminate: (job: number) => log.push(`terminate ${job}`),
    jobClose: (job: number) => log.push(`close ${job}`),
  } as unknown as NativeModule;
  const child = spawnWindowsJob('/bin/sh', ['-c', 'sleep 30'], {}, native);
  const killing = child.kill();
  process.kill(child.pid, 'SIGKILL'); // the fake terminate does not end the process
  await killing;
  assert.deepEqual(log, ['create', 'assign 7 true', 'terminate 7', 'terminate 7', 'close 7']);
});
