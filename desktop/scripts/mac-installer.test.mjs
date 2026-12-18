import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { createRequire } from "node:module";

import {
  requestedArch,
  validateDesktopBuildTarget,
} from "./desktop-build-target.mjs";

const desktopDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoDir = resolve(desktopDir, "..");
const mainDir = join(desktopDir, "src", "main");
const readTree = (dir) => readdirSync(join(mainDir, dir)).filter((n) => n.endsWith(".ts")).map((n) => readFileSync(join(mainDir, dir, n), "utf8")).join("\n");

test("desktop local install is offline and shared by all three operating systems", () => {
  const source = readTree("local-server");
  const payload = readTree("payload");
  for (const obsoleteNetworkStep of [
    "winget",
    "uv python install",
    "uv pip sync",
    "pip install",
    "curl ",
  ]) {
    assert.doesNotMatch(source, new RegExp(obsoleteNetworkStep, "i"));
    assert.doesNotMatch(payload, new RegExp(obsoleteNetworkStep, "i"));
  }
  assert.match(payload, /verifyFileHash/);
  assert.match(source + payload, /smoke/i);
  assert.match(payload, /restorePrevious/);
});

test("Windows macOS and Linux packages embed both source and runtime payloads", () => {
  const config = createRequire(import.meta.url)("../electron-builder.config.cjs");
  const targets = config.extraResources.map((entry) => entry.to);
  for (const resource of [
    "web",
    "shared",
    "server-ce.zip",
    "server-ce-manifest.json",
    "runtime-core.tar.gz",
    "runtime-manifest.json",
  ]) {
    assert.ok(targets.includes(resource), resource);
  }
});

test("minimize-to-tray destroys the close confirmation window", () => {
  // The confirmation window is hidden before it is destroyed, so it never lingers on screen.
  const source = readFileSync(join(mainDir, "windows", "close-confirm.ts"), "utf8");
  const decision = source.match(/win\.hide\(\);\s*win\.destroy\(\)/);
  assert.ok(decision, "close-confirm.ts must hide, then destroy the confirmation window");
});

test("CE project creation follows the provisioned desktop mode", () => {
  const deploymentStore = readFileSync(
    join(repoDir, "src", "frontend", "src", "stores", "deploymentModeStore.ts"),
    "utf8",
  );
  const projectComponent = (name) => {
    const overlayPath = join(
      repoDir,
      "ce",
      "overlay",
      "src",
      "frontend",
      "src",
      "components",
      "projects",
      name,
    );
    return existsSync(overlayPath)
      ? overlayPath
      : join(repoDir, "src", "frontend", "src", "components", "projects", name);
  };
  const projectsPanel = readFileSync(projectComponent("ProjectsPanel.tsx"), "utf8");
  const createModal = readFileSync(projectComponent("CreateProjectModal.tsx"), "utf8");

  assert.match(deploymentStore, /local_only'.*cloud: false, local: true/);
  assert.match(deploymentStore, /dual'.*cloud: true, local: true/);
  assert.match(projectsPanel, /projectCreationTargets\(isDesktop, provisionMode\)/);
  assert.match(projectsPanel, /if \(isDesktop && cloud && local\)/);
  assert.match(projectsPanel, /else if \(local\).*onClick=\{pickLocalFolder\}/);
  assert.match(projectsPanel, /else if \(cloud\).*setDraft/);
  assert.match(projectsPanel, /\/__desktop\/pick-local-folder/);
  assert.match(createModal, /if \(!projectCreationTargets\(isDesktop, provisionMode\)\.cloud\) return null/);
});

test("release builder validates dependencies and relocatable runtime before archiving", () => {
  const builder = readFileSync(join(desktopDir, "scripts", "build-runtime.mjs"), "utf8");
  const smoke = readFileSync(join(desktopDir, "scripts", "runtime-smoke.py"), "utf8");
  assert.match(builder, /--only-binary/);
  assert.match(builder, /"pip", "check"/);
  assert.match(builder, /runtime-smoke\.py/);
  assert.match(builder, /signMacRuntime/);
  assert.match(builder, /Resuming validated/);
  assert.match(smoke, /from api\.app import app/);
});

test("macOS release requires configured signing credentials without ad-hoc fallback", () => {
  const builder = readFileSync(join(desktopDir, "scripts", "build-runtime.mjs"), "utf8");
  const overlayWorkflow = join(
    repoDir,
    "ce",
    "overlay",
    ".github",
    "workflows",
    "desktop-release.yml",
  );
  const workflow = readFileSync(
    existsSync(overlayWorkflow)
      ? overlayWorkflow
      : join(repoDir, ".github", "workflows", "desktop-release.yml"),
    "utf8",
  );

  assert.match(builder, /assertMacosSigning\(\)/);
  assert.doesNotMatch(builder, /APPLE_SIGNING_IDENTITY\?\.trim\(\) \|\| "-"/);
  assert.match(builder, /\["--force", "--sign", identity\]/);

  const configureStepStart = workflow.indexOf("- name: Configure macOS signing");
  const buildStepStart = workflow.indexOf("- name: Build and publish release");
  assert.notEqual(configureStepStart, -1);
  assert.ok(buildStepStart > configureStepStart);

  const configureStep = workflow.slice(configureStepStart, buildStepStart);
  const buildStep = workflow.slice(buildStepStart);
  assert.match(configureStep, /APPLE_CERTIFICATE_SECRET/);
  assert.doesNotMatch(configureStep, /echo 'APPLE_SIGNING_IDENTITY=-'/);
  assert.match(configureStep, /exit 1/);
  assert.match(configureStep, /vars\.MACOS_SIGNING_MODE/);
  assert.match(configureStep, /HUGAGENT_MACOS_SIGNING_MODE/);
  assert.match(configureStep, /self-signed/);
  assert.match(configureStep, /\[A-Fa-f0-9\]\{40\}/);
  assert.doesNotMatch(buildStep, /APPLE_CERTIFICATE:/);
  assert.doesNotMatch(buildStep, /APPLE_CERTIFICATE_PASSWORD:/);
});

test("CE generation uses an isolated pinned release-builder dependency", () => {
  const prepare = readFileSync(join(desktopDir, "scripts", "prepare-bundle.mjs"), "utf8");
  const requirements = readFileSync(
    join(desktopDir, "requirements-desktop-build.txt"),
    "utf8",
  );
  assert.match(prepare, /--with-requirements/);
  assert.match(prepare, /requirements-desktop-build\.txt/);
  assert.match(prepare, /validateDesktopBuildTarget\(process\.argv\.slice\(2\)\)/);
  assert.match(requirements, /^PyYAML==\d+\.\d+\.\d+$/m);
});

test("runtime archive creation opts into Windows extended-length paths", () => {
  const archiveBuilder = readFileSync(
    join(desktopDir, "scripts", "create-runtime-archive.py"),
    "utf8",
  );
  assert.match(archiveBuilder, /def _long_path/);
  assert.match(archiveBuilder, /\\\\\\\\\?\\\\UNC/);
  assert.match(archiveBuilder, /source = _long_path/);
  assert.match(archiveBuilder, /output = _long_path/);
});

test("offline desktop builds reject universal and cross-architecture targets", () => {
  assert.equal(requestedArch(["--arch", "x64"]), "x64");
  assert.equal(requestedArch(["--universal"]), "universal");
  assert.equal(validateDesktopBuildTarget([], "darwin", "arm64"), "darwin-aarch64");
  assert.equal(validateDesktopBuildTarget(["--arm64"], "darwin", "arm64"), "darwin-aarch64");
  assert.throws(
    () => validateDesktopBuildTarget(["--universal"], "darwin", "arm64"),
    /separate installer/,
  );
  assert.throws(
    () => validateDesktopBuildTarget(["--arch=x64"], "darwin", "arm64"),
    /matching OS and CPU architecture/,
  );
  assert.throws(() => validateDesktopBuildTarget([], "freebsd", "x64"), /Unsupported/);
});

test("CI config supports pinned self-signing without notarization and rejects incomplete modes",
  { skip: process.platform === "win32" }, () => {
    const overlay = join(repoDir, "ce/overlay/.github/workflows/desktop-release.yml");
    const workflow = readFileSync(existsSync(overlay) ? overlay : join(repoDir, ".github/workflows/desktop-release.yml"), "utf8");
    const step = workflow.split("- name: Configure macOS signing")[1].split("- name: Import macOS signing identity")[0];
    const script = step.split("run: |\n")[1].split("\n").map((line) => line.slice(10)).join("\n");
    const directory = mkdtempSync(join(tmpdir(), "mac-signing-ci-"));
    const pin = "0123456789ABCDEF0123456789ABCDEF01234567";
    const env = {
      PATH: process.env.PATH, GITHUB_ENV: join(directory, "env"),
      APPLE_CERTIFICATE_SECRET: "fixture-p12", APPLE_CERTIFICATE_PASSWORD_SECRET: "fixture-password",
      APPLE_SIGNING_IDENTITY_SECRET: pin, MACOS_SIGNING_MODE: "self-signed",
    };
    try {
      const run = (changes = {}) => spawnSync("bash", ["-e", "-c", script], { env: { ...env, ...changes }, encoding: "utf8" });
      const result = run();
      assert.equal(result.status, 0, result.stderr);
      const exported = readFileSync(env.GITHUB_ENV, "utf8");
      assert.match(exported, /HUGAGENT_MACOS_SIGNING_MODE=self-signed/);
      assert.match(exported, new RegExp("APPLE_SIGNING_IDENTITY=" + pin));
      assert.doesNotMatch(exported, /APPLE_TEAM_ID|APPLE_PASSWORD|APPLE_CERTIFICATE/);
      assert.notEqual(run({ APPLE_SIGNING_IDENTITY_SECRET: "-" }).status, 0);
      assert.notEqual(run({ MACOS_SIGNING_MODE: "developer-id" }).status, 0);
      assert.notEqual(run({ MACOS_SIGNING_MODE: "typo" }).status, 0);
      assert.notEqual(run({ APPLE_CERTIFICATE_SECRET: "" }).status, 0);
      assert.equal(run({
        MACOS_SIGNING_MODE: "developer-id",
        APPLE_SIGNING_IDENTITY_SECRET: "Developer ID Application: Example (ABCDE12345)",
        APPLE_ID_SECRET: "example@example.invalid", APPLE_PASSWORD_SECRET: "fixture",
        APPLE_TEAM_ID_SECRET: "ABCDE12345",
      }).status, 0);
    } finally { rmSync(directory, { recursive: true, force: true }); }
  });
