import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import test from "node:test";
import { machOKind, macRuntimeSigningTargets, signingBatches } from "./macos-runtime-signing.mjs";

// A 64-bit executable header.
const MACH_O = Buffer.from("cffaedfe0c000001000000000200000000000000", "hex");

function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), "mac-runtime-signing-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const file = (name) => { const path = join(root, name); mkdirSync(join(path, ".."), { recursive: true }); writeFileSync(path, MACH_O); return path; };
  return { root, file };
}

test("framework helpers are signed before the framework executable and parent application", (t) => {
  const { root, file } = fixture(t);
  const framework = "native/libreoffice/Office.app/Contents/Frameworks/Python.framework";
  const main = file(`${framework}/Versions/3.12/Python`);
  const shortcut = file(`${framework}/Versions/3.12/Helpers/helper`);
  const helper = file(`${framework}/Versions/3.12/Helpers/Launcher.app/Contents/MacOS/Launcher`);
  const app = file("native/libreoffice/Office.app/Contents/MacOS/soffice");
  const { files: targets, bundles } = macRuntimeSigningTargets(root);
  const files = targets.map(({ path }) => path);
  assert.ok(files.indexOf(helper) < files.indexOf(main));
  assert.ok(files.indexOf(shortcut) < files.indexOf(main));
  assert.ok(files.indexOf(main) < files.indexOf(app));
  assert.ok(bundles.indexOf(join(root, framework)) < bundles.indexOf(join(root, "native/libreoffice/Office.app")));
});

test("Mach-O files are recognised by content, not by name", (t) => {
  const { root, file } = fixture(t);
  const write = (name, words) => {
    const path = file(name);
    writeFileSync(path, Buffer.from(words.flatMap((word) => [word >>> 24, word >>> 16, word >>> 8, word].map((byte) => byte & 0xff))));
    return path;
  };
  // 64-bit little-endian headers: magic, cpu type, cpu subtype, file type.
  assert.equal(machOKind(write("lib.so", [0xcffaedfe, 0, 0, 0x06000000])), "image");
  assert.equal(machOKind(write("python.o", [0xcffaedfe, 0, 0, 0x01000000])), "object");
  assert.equal(machOKind(write("universal", [0xcafebabe, 2, 0, 0])), "image");
  assert.equal(machOKind(write("A.class", [0xcafebabe, 61, 0, 0])), null);
  assert.equal(machOKind(write("script.py", [0x696d706f, 0x7274206f, 0x730a0a0a, 0])), null);
});

test("only the executables that need them get hardened-runtime exceptions", () => {
  const root = "/runtime";
  const driver = `${root}/python/lib/python3.11/site-packages/playwright/driver/node`;
  const names = (paths, mode) => signingBatches(root, paths, mode)
    .map(({ entitlements, paths: batch }) => [entitlements && basename(entitlements, ".entitlements.plist"), batch.length]);
  const paths = [`${root}/a.so`, `${root}/b.so`, driver, `${root}/python/bin/officecli`, `${root}/python/bin/python3.11`,
    `${root}/native/libreoffice/LibreOffice.app/Contents/MacOS/soffice`];
  assert.deepEqual(names(paths, "developer-id"),
    [[null, 2], ["node-jit", 1], ["officecli-jit", 1], [null, 1], ["libreoffice-jit", 1]]);
  assert.deepEqual(names(paths, "self-signed"),
    [[null, 2], ["node-jit", 1], ["officecli-jit", 1], ["python-self-signed", 1], ["libreoffice-self-signed", 1]]);
  assert.deepEqual(names(paths, "ad-hoc"), [[null, 6]]);
  assert.deepEqual(names(Array(201).fill(`${root}/a.so`), "developer-id"), [[null, 200], [null, 1]]);
});
