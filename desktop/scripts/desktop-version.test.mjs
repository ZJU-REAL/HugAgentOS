import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import { readDesktopVersion, resolveDesktopReleaseTag, setDesktopVersion } from "./desktop-version.mjs";
import { tempDir } from "./test-helpers.mjs";

function createDesktopFixture(t, versions = {}) {
  const root = tempDir(t, "hugagent-desktop-version-");
  const desktopDir = join(root, "desktop");
  mkdirSync(join(desktopDir, "native"), { recursive: true });
  writeFileSync(join(desktopDir, "package.json"), JSON.stringify({ version: versions.package || "1.2.3" }));
  writeFileSync(
    join(desktopDir, "package-lock.json"),
    JSON.stringify({
      version: versions.packageLock || "1.2.3",
      packages: { "": { version: versions.packageLockRoot || "1.2.3" } },
    }),
  );
  writeFileSync(
    join(desktopDir, "native", "Cargo.toml"),
    `[package]\nname = "hugagent-native"\nversion = "${versions.cargo || "1.2.3"}"\n\n[dependencies]\nnapi = { version = "2" }\n`,
  );
  writeFileSync(
    join(desktopDir, "native", "Cargo.lock"),
    `[[package]]\nname = "hugagent-native"\nversion = "${versions.cargoLock || "1.2.3"}"\n`,
  );
  return { root, desktopDir };
}

test("accepts matching desktop versions and release tag", (t) => {
  const { desktopDir } = createDesktopFixture(t);
  assert.equal(readDesktopVersion(desktopDir), "1.2.3");
  assert.deepEqual(resolveDesktopReleaseTag(desktopDir, "desktop-v1.2.3"), {
    version: "1.2.3",
    expectedTag: "desktop-v1.2.3",
  });
});

test("rejects mismatched desktop version files", (t) => {
  const { desktopDir } = createDesktopFixture(t, { cargo: "1.2.4" });
  assert.throws(() => readDesktopVersion(desktopDir), /Desktop version mismatch/);
});

test("rejects a release tag that does not match the desktop version", (t) => {
  const { desktopDir } = createDesktopFixture(t);
  assert.throws(() => resolveDesktopReleaseTag(desktopDir, "desktop-v1.2.2"), /received=desktop-v1\.2\.2, expected=desktop-v1\.2\.3/);
});

test("manual release derives its tag from the committed desktop version", (t) => {
  const { desktopDir } = createDesktopFixture(t);
  assert.deepEqual(resolveDesktopReleaseTag(desktopDir, ""), {
    version: "1.2.3",
    expectedTag: "desktop-v1.2.3",
  });
});

test("reads and updates Cargo.lock with Windows CRLF line endings", (t) => {
  const { desktopDir } = createDesktopFixture(t);
  writeFileSync(
    join(desktopDir, "native", "Cargo.lock"),
    '[[package]]\r\nname = "hugagent-native"\r\nversion = "1.2.3"\r\n',
  );
  assert.equal(readDesktopVersion(desktopDir), "1.2.3");
  assert.equal(setDesktopVersion(desktopDir, "1.3.0"), "1.3.0");
});

test("version command synchronizes every desktop manifest", (t) => {
  const { desktopDir } = createDesktopFixture(t);
  assert.equal(setDesktopVersion(desktopDir, "1.3.0"), "1.3.0");
  assert.equal(readDesktopVersion(desktopDir), "1.3.0");
  assert.deepEqual(resolveDesktopReleaseTag(desktopDir, "desktop-v1.3.0"), {
    version: "1.3.0",
    expectedTag: "desktop-v1.3.0",
  });
});

test("setting the version leaves the native module's dependency versions untouched", (t) => {
  const { desktopDir } = createDesktopFixture(t);
  assert.equal(setDesktopVersion(desktopDir, "1.4.0"), "1.4.0");
  const cargo = readFileSync(join(desktopDir, "native", "Cargo.toml"), "utf8");
  assert.match(cargo, /^version = "1\.4\.0"$/m);
  assert.match(cargo, /napi = \{ version = "2" \}/);
});
