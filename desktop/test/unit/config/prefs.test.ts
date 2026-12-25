// prefs.json handling.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import { setTimeout as sleep } from 'node:timers/promises';
import { createPrefs } from '../../../src/main/config/index.ts';
import { tempDir } from '../_helpers.ts';

test('many saves become one write; flush puts the last values on disk', async (t) => {
  const configDir = tempDir(t, 'prefs-');
  const prefs = createPrefs({ configDir });
  assert.equal(prefs.loadUiZoom(), null);
  for (let i = 0; i < 20; i++) prefs.saveUiZoom(1 + i / 100);
  prefs.saveCloseAction('minimize');
  // Served from memory before anything is written.
  assert.equal(prefs.loadUiZoom(), 1.19);
  assert.deepEqual(fs.readdirSync(configDir), []);
  await prefs.flush();
  assert.deepEqual(fs.readdirSync(configDir), ['prefs.json']);
  assert.equal(createPrefs({ configDir }).loadCloseAction(), 'minimize');
  assert.equal(createPrefs({ configDir }).loadUiZoom(), 1.19);
});

test('a quiet period writes on its own; an invalid file is ignored', async (t) => {
  const configDir = tempDir(t, 'prefs-');
  const prefs = createPrefs({ configDir }, { writeDelayMs: 10 });
  prefs.saveUiZoom(1.25);
  for (let i = 0; i < 200 && !fs.existsSync(path.join(configDir, 'prefs.json')); i++) await sleep(10);
  assert.equal(createPrefs({ configDir }).loadUiZoom(), 1.25);
  fs.writeFileSync(path.join(configDir, 'prefs.json'), '{"close_action":"exit","ui_zoom":"big"}');
  assert.equal(createPrefs({ configDir }).loadCloseAction(), null);
});
