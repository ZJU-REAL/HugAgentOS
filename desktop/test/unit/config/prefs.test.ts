// prefs.json handling and zoom sanitising.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { createPrefs, sanitizeZoom } from '../../../src/main/config/index.ts';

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

test('clearing the close action asks again; JSON keeps integral zoom as float', () => {
  const configDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hugagent-prefs-'));
  const prefs = createPrefs({ configDir });
  prefs.saveUiZoom(2);
  prefs.saveCloseAction(null);
  assert.equal(prefs.loadCloseAction(), null);
  assert.equal(fs.readFileSync(path.join(configDir, 'prefs.json'), 'utf8'), '{"close_action":null,"ui_zoom":2.0}');
});

test('unset zoom falls back to 1.0; invalid files are ignored', () => {
  const configDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hugagent-prefs-'));
  const prefs = createPrefs({ configDir });
  assert.equal(prefs.loadUiZoom(), 1);
  fs.writeFileSync(path.join(configDir, 'prefs.json'), '{"close_action":"exit","ui_zoom":"big"}');
  assert.equal(prefs.loadCloseAction(), null);
});

test('sanitize zoom falls back and clamps', () => {
  assert.equal(sanitizeZoom(null), 1.0);
  assert.equal(sanitizeZoom(Number.NaN), 1.0);
  assert.equal(sanitizeZoom(Number.POSITIVE_INFINITY), 1.0);
  assert.equal(sanitizeZoom(-4.0), 0.5);
  assert.equal(sanitizeZoom(99.0), 3.0);
  assert.equal(sanitizeZoom(1.25), 1.25);
});
