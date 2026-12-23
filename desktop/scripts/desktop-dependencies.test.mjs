import assert from "node:assert/strict";
import { appendFileSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  DESKTOP_TARGETS,
  DESKTOP_RUNTIME_INPUT_FILES,
  DESKTOP_REQUIREMENTS_FILE,
  desktopDependencyFingerprint,
  readAndValidateDesktopLock,
} from "./desktop-dependencies.mjs";
import { tempDir, writeFixtureFile } from "./test-helpers.mjs";

const desktopDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(desktopDir, "..");

const WINDOWS_DESKTOP_LOCK_FILE = DESKTOP_TARGETS["windows-x86_64"].lockFile;

function assertExactLock(lock) {
  const source = readFileSync(join(repoRoot, DESKTOP_REQUIREMENTS_FILE), "utf8")
    .match(/^agentscope @ https:\/\/github\.com\/agentscope-ai\/agentscope\/archive\/[a-f0-9]{40}\.tar\.gz$/m)?.[0];
  assert.ok(source, "AgentScope must use an immutable commit archive");
  assert.ok(readFileSync(join(repoRoot, "requirements.txt"), "utf8").split(/\r?\n/).includes(source));
  const lines = lock.split(/\r?\n/);
  for (const [index, line] of lines.entries()) {
    if (!/^[A-Za-z0-9_.-]+/.test(line)) continue;
    const requirement = line.replace(/ \\$/, "");
    if (requirement !== source) assert.match(requirement, /^[A-Za-z0-9_.-]+==[^\s]+$/);
    // The installer runs with --require-hashes.
    assert.match(lines[index + 1], /^ {4}--hash=sha256:[0-9a-f]{64}/, `${requirement} has no hash`);
  }
  assert.ok(lines.includes(`${source} \\`));
}

/** A repository copy that holds only the inputs of the Windows runtime fingerprint. */
function copyRuntimeInputs(t, transform = (contents) => contents) {
  const root = tempDir(t, "desktop-dependencies-");
  for (const file of [DESKTOP_REQUIREMENTS_FILE, WINDOWS_DESKTOP_LOCK_FILE, ...DESKTOP_RUNTIME_INPUT_FILES]) {
    writeFixtureFile(root, file, transform(readFileSync(join(repoRoot, file), "utf8")));
  }
  return root;
}

function requirementNames(contents) {
  return new Set(
    contents
      .split(/\r?\n/)
      .filter((line) => line && !line.startsWith(" ") && !line.startsWith("#"))
      .map((line) => line.match(/^([A-Za-z0-9_.-]+)/)?.[1])
      .filter(Boolean)
      .map((name) => name.toLowerCase().replaceAll("_", "-")),
  );
}

test("Windows lock keeps the vector store versions and no server storage backend", () => {
  const lock = readAndValidateDesktopLock(repoRoot, "windows-x86_64");
  const names = requirementNames(lock);
  for (const required of ["pymilvus", "milvus-lite"]) assert.ok(names.has(required), required);
  // Some platform locks pull boto3 through LiteLLM; it is not a storage backend.
  if (names.has("boto3"))
    assert.match(lock, /^boto3==[^\s]+ \\\r?\n(?:    --hash=.+\r?\n)+    # via litellm$/m);
  for (const excluded of ["oss2", "neo4j", "opensandbox", "psycopg2-binary", "e2b-code-interpreter"])
    assert.equal(names.has(excluded), false, excluded);
});

test("desktop dependency hash is independent of checkout line endings", (t) => {
  const fixture = copyRuntimeInputs(t, (contents) => contents.replaceAll("\n", "\r\n"));
  assert.equal(
    desktopDependencyFingerprint(fixture, "windows-x86_64"),
    desktopDependencyFingerprint(repoRoot, "windows-x86_64"),
  );
});

test("all supported desktop targets have exact Python 3.11 locks", () => {
  for (const [target, config] of Object.entries(DESKTOP_TARGETS)) {
    const lock = readAndValidateDesktopLock(repoRoot, target);
    assert.ok(requirementNames(lock).size > 100, `${target} lock is incomplete`);
    assertExactLock(lock);
  }
});

test("changing native tools or the runtime smoke check invalidates the cached runtime", (t) => {
  const fixture = copyRuntimeInputs(t);
  for (const file of ["desktop/native-tools.json", "desktop/scripts/runtime-smoke.py"]) {
    const before = desktopDependencyFingerprint(fixture, "windows-x86_64");
    appendFileSync(join(fixture, file), "\n");
    assert.notEqual(desktopDependencyFingerprint(fixture, "windows-x86_64"), before, file);
  }
});

test("changing Mac signing identity replaces the cached and installed runtime", () => {
  const old = { APPLE_SIGNING_IDENTITY: "-", HUGAGENT_ALLOW_ADHOC: "1" };
  const next = {
    APPLE_SIGNING_IDENTITY: "Developer ID Application: Example Company (ABCDE12345)",
    APPLE_TEAM_ID: "ABCDE12345",
  };
  for (const target of ["darwin-aarch64", "darwin-x86_64"]) {
    assert.notEqual(desktopDependencyFingerprint(repoRoot, target, old),
      desktopDependencyFingerprint(repoRoot, target, next));
    assert.equal(desktopDependencyFingerprint(repoRoot, target, next),
      desktopDependencyFingerprint(repoRoot, target, { ...next, APPLE_PASSWORD: "rotated-password" }));
    const selfSigned = { HUGAGENT_MACOS_SIGNING_MODE: "self-signed", APPLE_SIGNING_IDENTITY: "abcdef0123456789abcdef0123456789abcdef01" };
    const pinned = desktopDependencyFingerprint(repoRoot, target, selfSigned);
    assert.notEqual(pinned, desktopDependencyFingerprint(repoRoot, target, { ...selfSigned, HUGAGENT_MACOS_SIGNING_MODE: "developer-id" }));
    assert.notEqual(pinned, desktopDependencyFingerprint(repoRoot, target, { ...selfSigned, APPLE_SIGNING_IDENTITY: "1".repeat(40) }));
  }
  assert.equal(desktopDependencyFingerprint(repoRoot, "windows-x86_64", old),
    desktopDependencyFingerprint(repoRoot, "windows-x86_64", next));
});

// Published runtimes are reused by fingerprint, so a runtime input missing from
// the list would ship an unchanged runtime even though its content should change.
test("runtime fingerprint covers every repository file the runtime build reads", () => {
  // Downloads previously published bytes; it never shapes runtime contents.
  const fetchOnly = new Set(["desktop/scripts/published-runtime.mjs"]);
  const referenced = new Set();
  const scan = (script) => {
    if (referenced.has(script) || fetchOnly.has(script)) return;
    referenced.add(script);
    const source = readFileSync(join(repoRoot, script), "utf8");
    for (const [, name] of source.matchAll(/ from "\.\/([^"]+)";$/gm)) scan(`desktop/scripts/${name}`);
    for (const [, name] of source.matchAll(/join\(desktopDir, "scripts", "([^"]+)"\)/g)) referenced.add(`desktop/scripts/${name}`);
    for (const [, name] of source.matchAll(/entitlements\("([^"]+)"\)/g)) referenced.add(`desktop/scripts/${name}.entitlements.plist`);
    for (const [, name] of source.matchAll(/join\(repoRoot, "([^"]+)"\)/g)) referenced.add(name);
    for (const [, name] of source.matchAll(/join\(desktopDir, "([^"]+)"\)/g)) {
      if (name !== "generated") referenced.add(`desktop/${name}`);
    }
    for (const [, name] of source.matchAll(/"([\w.-]+-(?:LICENSE|COPYING|NOTICES|THIRD_PARTY_NOTICES)\.(?:txt|md))"/g)) {
      referenced.add(`desktop/licenses/${name}`);
    }
  };
  scan("desktop/scripts/build-runtime.mjs");

  assert.ok(referenced.size > 15, "the reference scan found too few files");
  for (const path of referenced) {
    if (fetchOnly.has(path)) continue;
    const covered = DESKTOP_RUNTIME_INPUT_FILES.some((input) => input === path || input.startsWith(`${path}/`));
    assert.ok(covered, `${path} is read by the runtime build but missing from DESKTOP_RUNTIME_INPUT_FILES`);
  }
});
