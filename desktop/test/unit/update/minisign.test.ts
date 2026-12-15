import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { generateKeyPair, parseSecretKey, scryptParams, signFile, writeSignature } from '../../../scripts/minisign.mjs';
import { UPDATER_PUBLIC_KEY, parsePublicKey, verifyFile } from '../../../src/main/update/minisign.ts';
import { KEY, SIGNATURE } from './fixtures.ts';

const scratch = (t: test.TestContext) => {
  const dir = mkdtempSync(join(tmpdir(), 'minisign-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
};

const packageOf = (t: test.TestContext, text: string) => {
  const file = join(scratch(t), 'pkg');
  writeFileSync(file, text);
  return file;
};

test('signature rejects tampered package', async (t) => {
  await verifyFile(packageOf(t, 'test'), SIGNATURE, KEY);
  await assert.rejects(verifyFile(packageOf(t, 'tampered'), SIGNATURE, KEY), /verification failed/);
  await assert.rejects(verifyFile(packageOf(t, 'test'), 'invalid', KEY), /invalid signature/);
});

test('a tampered trusted comment, another key or a non-prehashed signature is rejected', async (t) => {
  const file = packageOf(t, 'test');
  const edited = (from: string, to: string) => Buffer.from(Buffer.from(SIGNATURE, 'base64').toString().replace(from, to)).toString('base64');
  await assert.rejects(verifyFile(file, edited('file:test', 'file:evil'), KEY), /trusted comment/);
  await assert.rejects(verifyFile(file, SIGNATURE, generateKeyPair().publicKey), /key id/);
  await assert.rejects(verifyFile(file, edited('RUQf', 'RWQf'), KEY), /unsupported signature algorithm/);
});

test('the shipped public key is the updater key installed clients trust (id 28228CD179B81766)', () => {
  assert.equal(parsePublicKey(UPDATER_PUBLIC_KEY).keyId.reverse().toString('hex').toUpperCase(), '28228CD179B81766');
});

test('prehashed signatures from the build signer verify on files and fail after tampering', async (t) => {
  const dir = scratch(t);
  const pair = generateKeyPair();
  const file = join(dir, 'HugAgentOS_1.0.6_x64-setup.exe');
  writeFileSync(file, Buffer.alloc(3 * 1024 * 1024, 7));
  const signature = await signFile(file, parseSecretKey(pair.secret));
  assert.match(Buffer.from(signature, 'base64').toString(), /^untrusted comment: .*\n.*\ntrusted comment: timestamp:\d+\tfile:HugAgentOS_1\.0\.6_x64-setup\.exe\n/);
  await verifyFile(file, signature, pair.publicKey);
  writeFileSync(file, Buffer.alloc(3 * 1024 * 1024, 8));
  await assert.rejects(verifyFile(file, signature, pair.publicKey), /verification failed/);
});

test('password-protected keys decrypt with libsodium scrypt parameters', async (t) => {
  assert.deepEqual(scryptParams(1048576n, 33554432n), { N: 32768, r: 8, p: 1 });
  const pair = generateKeyPair('s3cret');
  assert.throws(() => parseSecretKey(pair.secret, 'wrong'), /wrong HUGAGENT_UPDATER_PRIVATE_KEY_PASSWORD/);
  const file = join(scratch(t), 'HugAgentOS.app.tar.gz');
  writeFileSync(file, 'archive');
  await writeSignature(file, { HUGAGENT_UPDATER_PRIVATE_KEY: pair.secret, HUGAGENT_UPDATER_PRIVATE_KEY_PASSWORD: 's3cret' });
  await verifyFile(file, readFileSync(`${file}.sig`, 'utf8'), pair.publicKey);
  await assert.rejects(writeSignature(file, {}), /HUGAGENT_UPDATER_PRIVATE_KEY is required/);
});
