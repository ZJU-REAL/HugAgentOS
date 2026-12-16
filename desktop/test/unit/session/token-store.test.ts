// Session token storage.
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import type { CredentialStore } from '../../../src/main/contracts/index.ts';
import { DEFAULT_CREDENTIAL_PREFIX as P } from '../../../src/main/config/brand.ts';
import { accountKey, canonicalConfigDir, verbatimPath, createTokenStore, loadToken } from '../../../src/main/session/index.ts';

class MemoryStore implements CredentialStore {
  values = new Map<string, string>();
  fail = false;
  read(key: string) {
    return this.values.get(key) ?? null;
  }
  write(key: string, token: string) {
    if (this.fail) throw new Error('locked');
    this.values.set(key, token);
  }
  delete(key: string) {
    this.values.delete(key);
  }
}

const scratch = (name: string) => fs.mkdtempSync(path.join(os.tmpdir(), `hugagent-auth-${name}-`));

test('an unavailable credential store reads as logged out', (t) => {
  t.mock.method(console, 'error', () => {});
  const store: CredentialStore = { read() { throw new Error('locked'); }, write() {}, delete() {} };
  assert.equal(loadToken(scratch('locked'), 'https://cloud', store, P), null);
});

test('credentials are scoped to cloud and installation', () => {
  assert.notEqual(accountKey('/app-a', 'https://cloud', P), accountKey('/app-b', 'https://cloud', P));
  assert.notEqual(accountKey('/app-a', 'https://cloud', P), accountKey('/app-a', 'https://other', P));
  assert.equal(accountKey('/app-a', 'https://cloud', P), accountKey('/app-a', 'https://cloud/', P));
});

test('account key hashes canonical path, NUL and trimmed base', () => {
  const dir = scratch('key');
  const real = verbatimPath(fs.realpathSync.native(dir));
  const expected = crypto.createHash('sha256').update(`${real}\0https://cloud.test`).digest('hex');
  assert.equal(accountKey(dir, 'https://cloud.test//', P), `HugAgentOS/session/${expected}`);
  // A brand build keeps its own prefix (ExampleAgent: `ExampleAgent/session/…` in the same store).
  assert.equal(accountKey(dir, 'https://cloud.test//', 'ExampleAgent'), `ExampleAgent/session/${expected}`);
  // A missing directory is hashed as given (canonicalize() failed).
  const missing = path.join(dir, 'missing');
  const raw = crypto.createHash('sha256').update(`${missing}\0b`).digest('hex');
  assert.equal(accountKey(missing, 'b', P), `HugAgentOS/session/${raw}`);
});

test('windows canonical paths get the \\?\\ verbatim prefix', () => {
  // canonicalConfigDir only adds the prefix to resolved Windows-shaped paths; simulate via a
  // non-existent path: it is returned untouched (canonicalize failure keeps the input).
  assert.equal(canonicalConfigDir('C:\\does\\not\\exist'), 'C:\\does\\not\\exist');
  assert.equal(verbatimPath('C:\\Users\\u\\AppData\\Roaming\\com.hugagent.desktop'), '\\\\?\\C:\\Users\\u\\AppData\\Roaming\\com.hugagent.desktop');
  assert.equal(verbatimPath('\\\\srv\\share\\cfg'), '\\\\?\\UNC\\srv\\share\\cfg');
  assert.equal(verbatimPath('\\\\?\\C:\\x'), '\\\\?\\C:\\x');
  assert.equal(verbatimPath('/Users/u/Library'), '/Users/u/Library');
});

test('save/clear honour the auth-cleared tombstone', () => {
  const dir = scratch('tombstone');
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
});
