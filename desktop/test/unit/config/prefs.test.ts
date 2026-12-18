// prefs.json handling.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { setTimeout as sleep } from 'node:timers/promises';
import { createPrefs } from '../../../src/main/config/index.ts';

const tempDir = () => fs.mkdtempSync(path.join(os.tmpdir(), 'hugagent-prefs-'));

test('many saves become one write; flush puts the last values on disk', async () => {
  const configDir = tempDir();
  const prefs = createPrefs({ configDir });
  for (let i = 0; i < 20; i++) {
    prefs.saveCloseAction('minimize');
    prefs.saveUiZoom(1 + i / 100);
  }
  // Served from memory before anything is written.
  assert.equal(prefs.loadCloseAction(), 'minimize');
  assert.equal(prefs.loadUiZoom(), 1.19);
  assert.equal(fs.existsSync(path.join(configDir, 'prefs.json')), false);
  await prefs.flush();
  assert.deepEqual(fs.readdirSync(configDir), ['prefs.json']);
  assert.equal(fs.readFileSync(path.join(configDir, 'prefs.json'), 'utf8'), '{"close_action":"minimize","ui_zoom":1.19}');
  await prefs.flush(); // nothing pending: no write, no error
});

test('a quiet period writes on its own', async () => {
  const configDir = tempDir();
  const prefs = createPrefs({ configDir }, { writeDelayMs: 10 });
  prefs.saveUiZoom(1.5);
  prefs.saveUiZoom(1.25);
  await sleep(50);
  await prefs.flush();
  assert.equal(fs.readFileSync(path.join(configDir, 'prefs.json'), 'utf8'), '{"close_action":null,"ui_zoom":1.25}');
});

test('clearing the close action asks again', async () => {
  const configDir = tempDir();
  const prefs = createPrefs({ configDir });
  prefs.saveUiZoom(2);
  prefs.saveCloseAction(null);
  assert.equal(prefs.loadCloseAction(), null);
  await prefs.flush();
  assert.equal(fs.readFileSync(path.join(configDir, 'prefs.json'), 'utf8'), '{"close_action":null,"ui_zoom":2}');
  // A fresh instance reads what was written.
  assert.equal(createPrefs({ configDir }).loadUiZoom(), 2);
});

test('unset zoom reads as null; invalid files are ignored', () => {
  const configDir = tempDir();
  assert.equal(createPrefs({ configDir }).loadUiZoom(), null);
  fs.writeFileSync(path.join(configDir, 'prefs.json'), '{"close_action":"exit","ui_zoom":"big"}');
  assert.equal(createPrefs({ configDir }).loadCloseAction(), null);
});
