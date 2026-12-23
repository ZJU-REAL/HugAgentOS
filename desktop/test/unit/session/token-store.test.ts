// Session token storage.
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import type { CredentialStore } from '../../../src/main/contracts/index.ts';
import { DEFAULT_CREDENTIAL_PREFIX as P } from '../../../src/main/config/brand.ts';
import { accountKey, verbatimPath, createTokenStore, loadToken } from '../../../src/main/session/index.ts';
import { MemoryStore, tempDir } from '../_helpers.ts';

test('an unavailable credential store reads as logged out', (t) => {
  t.mock.method(console, 'error', () => {});
  const store: CredentialStore = { read() { throw new Error('locked'); }, write() {}, delete() {} };
  assert.equal(loadToken(tempDir(t, 'auth-'), 'https://cloud', store, P), null);
});

test('account key hashes canonical path, NUL and trimmed base', (t) => {
  const dir = tempDir(t, 'auth-');
  const real = verbatimPath(fs.realpathSync.native(dir));
  const expected = crypto.createHash('sha256').update(`${real}\0https://cloud.test`).digest('hex');
  assert.equal(accountKey(dir, 'https://cloud.test//', P), `HugAgentOS/session/${expected}`);
  assert.notEqual(accountKey(dir, 'https://other.test', P), accountKey(dir, 'https://cloud.test', P));
  // A brand build keeps its own prefix (ExampleAgent: `ExampleAgent/session/…` in the same store).
  assert.equal(accountKey(dir, 'https://cloud.test//', 'ExampleAgent'), `ExampleAgent/session/${expected}`);
  // A missing directory is hashed as given (canonicalize() failed).
  const missing = path.join(dir, 'missing');
  const raw = crypto.createHash('sha256').update(`${missing}\0b`).digest('hex');
  assert.equal(accountKey(missing, 'b', P), `HugAgentOS/session/${raw}`);
});

test('windows canonical paths get the \\?\\ verbatim prefix', () => {
  assert.equal(verbatimPath('C:\\Users\\u\\AppData\\Roaming\\com.hugagent.desktop'), '\\\\?\\C:\\Users\\u\\AppData\\Roaming\\com.hugagent.desktop');
  assert.equal(verbatimPath('\\\\srv\\share\\cfg'), '\\\\?\\UNC\\srv\\share\\cfg');
  assert.equal(verbatimPath('\\\\?\\C:\\x'), '\\\\?\\C:\\x');
  assert.equal(verbatimPath('/Users/u/Library'), '/Users/u/Library');
});

test('save/clear honour the auth-cleared tombstone', (t) => {
  const dir = tempDir(t, 'auth-');
  const store = new MemoryStore();
  const tokens = createTokenStore({ configDir: dir }, store, P);
  tokens.save('https://cloud', 'tok');
  assert.ok(!fs.existsSync(path.join(dir, 'auth-cleared')));
  assert.equal(tokens.load('https://cloud/'), 'tok');
  tokens.clear('https://cloud');
  assert.ok(fs.existsSync(path.join(dir, 'auth-cleared')));
  assert.equal(tokens.load('https://cloud'), null);
  // Credential store unavailable while saving: the tombstone stays, no plaintext fallback.
  store.fail = true;
  tokens.save('https://cloud', 'tok2');
  assert.ok(fs.existsSync(path.join(dir, 'auth-cleared')));
  assert.equal(tokens.load('https://cloud'), null);
  assert.deepEqual(fs.readdirSync(dir), ['auth-cleared']);
  // An entry the store could not delete does not bring the old account back.
  store.values.set(accountKey(dir, 'https://cloud', P), 'old');
  assert.equal(tokens.load('https://cloud'), null);
});
