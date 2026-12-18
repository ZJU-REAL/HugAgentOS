import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { slimArtifactName, writeUpdateBundleInputs } from "./update-bundle.mjs";

const require = createRequire(import.meta.url);

function scratch(t) {
  const root = mkdtempSync(join(tmpdir(), "update-bundle-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  return root;
}

function loadConfig(env) {
  const saved = { ...process.env };
  Object.assign(process.env, env);
  try {
    delete require.cache[require.resolve("../electron-builder.config.cjs")];
    return require("../electron-builder.config.cjs");
  } finally {
    for (const key of Object.keys(env)) delete process.env[key];
    Object.assign(process.env, saved);
  }
}

test("slim artifacts are named so publishing requires their runtime", () => {
  assert.equal(slimArtifactName("HugAgentOS_1.0.6_x64-setup.exe"), "HugAgentOS_1.0.6_x64-update-setup.exe");
  assert.equal(slimArtifactName("HugAgentOS_1.0.6_x64-setup.exe.sig"), "HugAgentOS_1.0.6_x64-update-setup.exe.sig");
  assert.equal(slimArtifactName("HugAgentOS.app.tar.gz"), "HugAgentOS-update.app.tar.gz");
  assert.equal(slimArtifactName("HugAgentOS_1.0.6_amd64.AppImage.sig"), "HugAgentOS_1.0.6_amd64-update.AppImage.sig");
  assert.equal(slimArtifactName("HugAgentOS.app"), null);
  // publish-desktop.py recognises slim packages with this pattern.
  for (const name of ["a-update-setup.exe", "a-update.app.tar.gz", "a-update.AppImage", "a-update.deb"]) {
    assert.match(name, /-update[-_.]/);
  }
});

test("the update flavor swaps only the runtime archive and builds the updater artifact", () => {
  const config = loadConfig({ HUGAGENT_DESKTOP_BUNDLE: "update" });
  const runtime = config.extraResources.filter((entry) => entry.to === "runtime-core.tar.gz");
  assert.equal(runtime.length, 1);
  assert.match(runtime[0].from, /generated[/\\]update[/\\]runtime-core\.tar\.gz$/);
  assert.equal(config.directories.output, "release-update");
  assert.match(config.win.artifactName, /-update-setup\.\$\{ext\}$/);
  assert.deepEqual(config.mac.target.map((t) => t.target), ["dir"]);
  const full = loadConfig({ HUGAGENT_DESKTOP_BUNDLE: "full" });
  assert.match(full.extraResources.find((entry) => entry.to === "runtime-core.tar.gz").from, /generated[/\\]runtime-core\.tar\.gz$/);
  assert.deepEqual(full.mac.target.map((t) => t.target), ["dmg", "dir"]);
});

test("update inputs need the matching full build and leave its runtime cache intact", (t) => {
  const root = scratch(t);
  const build = { version: "1.0.6", target: "darwin-aarch64", hybridOnly: false, uos: false };
  assert.throws(() => writeUpdateBundleInputs(root, build), /run the full build/);
  mkdirSync(join(root, "generated", "server-ce"), { recursive: true });
  for (const name of ["runtime-core.tar.gz", "runtime-manifest.json", "server-ce.zip"]) {
    writeFileSync(join(root, "generated", name), "full");
  }
  const prepare = (version, flavor) => {
    writeFileSync(join(root, "generated", "server-ce", "desktop-bundle.json"), JSON.stringify({ desktop_version: version }));
    writeFileSync(join(root, "generated", "bundle-flavor.json"),
      JSON.stringify({ schema: 1, flavor, target: "darwin-aarch64", hybrid_only: false, uos: false }));
  };
  prepare("1.0.5", "full");
  assert.throws(() => writeUpdateBundleInputs(root, build), /holds version=1\.0\.5 .* needs version=1\.0\.6/);
  prepare("1.0.6", "thin");
  assert.throws(() => writeUpdateBundleInputs(root, build), /flavor=thin/);
  prepare("1.0.6", "full");
  assert.throws(() => writeUpdateBundleInputs(root, { ...build, hybridOnly: true }), /hybrid_only=false/);
  const placeholder = writeUpdateBundleInputs(root, build);
  assert.equal(readFileSync(placeholder, "utf8"), "");
  assert.equal(readFileSync(join(root, "generated", "runtime-core.tar.gz"), "utf8"), "full");
});
