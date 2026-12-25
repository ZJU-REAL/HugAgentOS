import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import { readDesktopVersion, resolveDesktopReleaseTag, setDesktopVersion } from "./desktop-version.mjs";
import { tempDir, writeFixtureFile } from "./test-helpers.mjs";

function createDesktopFixture(t, cargo = "1.2.3") {
  const desktopDir = tempDir(t, "hugagent-desktop-version-");
  writeFixtureFile(desktopDir, "package.json", JSON.stringify({ version: "1.2.3" }));
  writeFixtureFile(desktopDir, "package-lock.json",
    JSON.stringify({ version: "1.2.3", packages: { "": { version: "1.2.3" } } }));
  writeFixtureFile(desktopDir, "native/Cargo.toml",
    `[package]\nname = "hugagent-native"\nversion = "${cargo}"\n\n[dependencies]\nnapi = { version = "2" }\n`);
  writeFixtureFile(desktopDir, "native/Cargo.lock", '[[package]]\nname = "hugagent-native"\nversion = "1.2.3"\n');
  return desktopDir;
}

test("accepts matching desktop versions and release tag", (t) => {
  const desktopDir = createDesktopFixture(t);
  assert.equal(readDesktopVersion(desktopDir), "1.2.3");
  assert.deepEqual(resolveDesktopReleaseTag(desktopDir, "desktop-v1.2.3"), {
    version: "1.2.3",
    expectedTag: "desktop-v1.2.3",
  });
  assert.equal(resolveDesktopReleaseTag(desktopDir, "").expectedTag, "desktop-v1.2.3");
  assert.throws(() => resolveDesktopReleaseTag(desktopDir, "desktop-v1.2.2"), /received=desktop-v1\.2\.2, expected=desktop-v1\.2\.3/);
});

test("rejects mismatched desktop version files", (t) => {
  const desktopDir = createDesktopFixture(t, "1.2.4");
  assert.throws(() => readDesktopVersion(desktopDir), /Desktop version mismatch/);
});

test("reads and updates Cargo.lock with Windows CRLF line endings", (t) => {
  const desktopDir = createDesktopFixture(t);
  writeFileSync(
    join(desktopDir, "native", "Cargo.lock"),
    '[[package]]\r\nname = "hugagent-native"\r\nversion = "1.2.3"\r\n',
  );
  assert.equal(readDesktopVersion(desktopDir), "1.2.3");
  assert.equal(setDesktopVersion(desktopDir, "1.3.0"), "1.3.0");
});

test("version command synchronizes every manifest and leaves the native module's dependencies untouched", (t) => {
  const desktopDir = createDesktopFixture(t);
  assert.equal(setDesktopVersion(desktopDir, "1.4.0"), "1.4.0");
  const cargo = readFileSync(join(desktopDir, "native", "Cargo.toml"), "utf8");
  assert.match(cargo, /^version = "1\.4\.0"$/m);
  assert.match(cargo, /napi = \{ version = "2" \}/);
});
