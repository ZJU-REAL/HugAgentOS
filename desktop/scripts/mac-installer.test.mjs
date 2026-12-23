import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { dirname, extname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

import { currentDesktopTarget } from "./desktop-dependencies.mjs";
import { tempDir } from "./test-helpers.mjs";

const desktopDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoDir = resolve(desktopDir, "..");
const mainDir = join(desktopDir, "src", "main");
/** A repository file as the community edition ships it. */
const readCeFile = (path) => {
  const overlay = join(repoDir, "ce", "overlay", path);
  return readFileSync(existsSync(overlay) ? overlay : join(repoDir, path), "utf8");
};

test("Windows macOS and Linux packages embed both source and runtime payloads", () => {
  const config = createRequire(import.meta.url)("../electron-builder.config.cjs");
  const targets = config.extraResources.map((entry) => entry.to);
  for (const resource of ["web", "shared", "server-ce.zip", "server-ce-manifest.json", "runtime-core.tar.gz", "runtime-manifest.json"]) {
    assert.ok(targets.includes(resource), resource);
  }
});

test("packages carry the icon files each platform's tray loads", () => {
  const config = createRequire(import.meta.url)("../electron-builder.config.cjs");
  const icons = config.extraResources.find((entry) => entry.to === "icons");
  assert.ok(icons, "resources/icons is not packaged: the tray icon would be blank");
  const packaged = readdirSync(icons.from).filter((name) => icons.filter.includes(`*${extname(name)}`));
  for (const platform of ["win32", "darwin", "linux"]) {
    const source = readFileSync(join(mainDir, "platform", `${platform}.ts`), "utf8");
    const names = source.match(/(?:iconFrom|firstExisting)\(\w+, \[([^\]]+)\]/)?.[1].match(/[^',\s]+/g);
    assert.ok(names?.length, `${platform}: tray icon names not found`);
    for (const name of names) assert.ok(packaged.includes(name), `${platform}: ${name}`);
  }
});

test("packages are built for the build machine only", () => {
  assert.equal(currentDesktopTarget("darwin", "arm64"), "darwin-aarch64");
  assert.equal(currentDesktopTarget("linux", "arm64"), "linux-aarch64");
  assert.throws(() => currentDesktopTarget("freebsd", "x64"), /Unsupported/);
  const result = spawnSync(process.execPath, [join(desktopDir, "scripts", "build-desktop.mjs"), "full", "--universal"], { encoding: "utf8" });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Unknown option --universal.*this machine's OS and CPU only/);
});

test("CI config supports pinned self-signing without notarization and rejects incomplete modes",
  { skip: process.platform === "win32" }, (t) => {
    const workflow = readCeFile(".github/workflows/desktop-release.yml");
    const step = workflow.split("- name: Configure macOS signing")[1].split("- name: Import macOS signing identity")[0];
    const script = step.split("run: |\n")[1].split("\n").map((line) => line.slice(10)).join("\n");
    const directory = tempDir(t, "mac-signing-ci-");
    const pin = "0123456789ABCDEF0123456789ABCDEF01234567";
    const env = {
      PATH: process.env.PATH, GITHUB_ENV: join(directory, "env"),
      APPLE_CERTIFICATE_SECRET: "fixture-p12", APPLE_CERTIFICATE_PASSWORD_SECRET: "fixture-password",
      APPLE_SIGNING_IDENTITY_SECRET: pin, MACOS_SIGNING_MODE: "self-signed",
    };
    const run = (changes = {}) => spawnSync("bash", ["-e", "-c", script], { env: { ...env, ...changes }, encoding: "utf8" });
    const result = run();
    assert.equal(result.status, 0, result.stderr);
    const exported = readFileSync(env.GITHUB_ENV, "utf8");
    assert.match(exported, /HUGAGENT_MACOS_SIGNING_MODE=self-signed/);
    assert.match(exported, new RegExp("APPLE_SIGNING_IDENTITY=" + pin));
    assert.doesNotMatch(exported, /APPLE_TEAM_ID|APPLE_PASSWORD|APPLE_CERTIFICATE/);
    for (const incomplete of [{ APPLE_SIGNING_IDENTITY_SECRET: "-" }, { MACOS_SIGNING_MODE: "developer-id" }, { MACOS_SIGNING_MODE: "typo" }, { APPLE_CERTIFICATE_SECRET: "" }]) {
      assert.notEqual(run(incomplete).status, 0, JSON.stringify(incomplete));
    }
    assert.equal(run({
      MACOS_SIGNING_MODE: "developer-id",
      APPLE_SIGNING_IDENTITY_SECRET: "Developer ID Application: Example (ABCDE12345)",
      APPLE_ID_SECRET: "example@example.invalid", APPLE_PASSWORD_SECRET: "fixture",
      APPLE_TEAM_ID_SECRET: "ABCDE12345",
    }).status, 0);
  });
