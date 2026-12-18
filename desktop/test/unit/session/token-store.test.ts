// Session token storage.
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import type { CredentialStore } from '../../../src/main/contracts/index.ts';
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

test('legacy token migrates without plaintext fallback', () => {
  for (const fail of [false, true]) {
    const dir = scratch(String(fail));
    fs.writeFileSync(path.join(dir, 'auth.json'), '{"token":"legacy-session"}');
    const store = new MemoryStore();
    store.fail = fail;
    assert.equal(loadToken(dir, 'https://cloud', store), 'legacy-session');
    assert.ok(!fs.existsSync(path.join(dir, 'auth.json')));
    assert.equal(store.values.size > 0, !fail);
    // A failed migration leaves the tombstone: the next launch starts logged out.
    assert.equal(fs.existsSync(path.join(dir, 'auth-cleared')), fail);
    fs.rmSync(dir, { recursive: true });
  }
});

test('credentials are scoped to cloud and installation', () => {
  assert.notEqual(accountKey('/app-a', 'https://cloud'), accountKey('/app-b', 'https://cloud'));
  assert.notEqual(accountKey('/app-a', 'https://cloud'), accountKey('/app-a', 'https://other'));
  assert.equal(accountKey('/app-a', 'https://cloud'), accountKey('/app-a', 'https://cloud/'));
});

test('account key hashes canonical path, NUL and trimmed base (unchanged from 1.0.x)', () => {
  const dir = scratch('key');
  const real = verbatimPath(fs.realpathSync.native(dir));
  const expected = crypto.createHash('sha256').update(`${real}\0https://cloud.test`).digest('hex');
  assert.equal(accountKey(dir, 'https://cloud.test//'), `HugAgentOS/session/${expected}`);
  // A missing directory is hashed as given (canonicalize() failed).
  const missing = path.join(dir, 'missing');
  const raw = crypto.createHash('sha256').update(`${missing}\0b`).digest('hex');
  assert.equal(accountKey(missing, 'b'), `HugAgentOS/session/${raw}`);
});

test('windows canonical paths get the \\?\\ verbatim prefix (unchanged from 1.0.x)', () => {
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
  const tokens = createTokenStore({ configDir: dir }, store);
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
