// prefs.json handling.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { createPrefs } from '../../../src/main/config/index.ts';

test('concurrent fields survive atomic updates', () => {
  const configDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hugagent-prefs-'));
  const prefs = createPrefs({ configDir });
  for (let i = 0; i < 20; i++) {
    prefs.saveCloseAction('minimize');
    prefs.saveUiZoom(1.25);
  }
  assert.equal(prefs.loadCloseAction(), 'minimize');
  assert.equal(prefs.loadUiZoom(), 1.25);
  assert.equal(fs.readdirSync(configDir).length, 1);
  assert.equal(fs.readFileSync(path.join(configDir, 'prefs.json'), 'utf8'), '{"close_action":"minimize","ui_zoom":1.25}');
});

test('clearing the close action asks again', () => {
  const configDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hugagent-prefs-'));
  const prefs = createPrefs({ configDir });
  prefs.saveUiZoom(2);
  prefs.saveCloseAction(null);
  assert.equal(prefs.loadCloseAction(), null);
  assert.equal(fs.readFileSync(path.join(configDir, 'prefs.json'), 'utf8'), '{"close_action":null,"ui_zoom":2}');
});

test('unset zoom reads as null; invalid files are ignored', () => {
  const configDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hugagent-prefs-'));
  const prefs = createPrefs({ configDir });
  assert.equal(prefs.loadUiZoom(), null);
  fs.writeFileSync(path.join(configDir, 'prefs.json'), '{"close_action":"exit","ui_zoom":"big"}');
  assert.equal(prefs.loadCloseAction(), null);
});
