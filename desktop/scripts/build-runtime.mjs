import { spawnSync } from "node:child_process";
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import * as tar from "tar";

import { assertMacosSigning } from "./macos-signing.mjs";
import { signMacRuntime } from "./macos-runtime-signing.mjs";
import {
  assertPinnedUv,
  currentDesktopTarget,
  desktopDependencyFingerprint,
  desktopTargetConfig,
  readAndValidateDesktopLock,
} from "./desktop-dependencies.mjs";
import { pruneBytecodeCaches, pruneRuntime, treeSize } from "./prune-runtime.mjs";
import { fetchPublishedRuntime } from "./published-runtime.mjs";
import { relocatePython } from "./relocate-python.mjs";
import { hashFile, run } from "./process-utils.mjs";

// Compresses the archive; runs in an isolated `uv run` environment on the release builder only.
const ZSTANDARD = "zstandard==0.25.0";

export function buildDesktopRuntime({ desktopDir, repoRoot, sourceRoot, python }) {
  assertMacosSigning();
  const target = currentDesktopTarget();
  const config = desktopTargetConfig(target);
  const dependencyFingerprint = desktopDependencyFingerprint(repoRoot, target);
  const generatedDir = join(desktopDir, "generated");
  const archive = join(generatedDir, "runtime-core.tar.gz");
  const manifestPath = join(generatedDir, "runtime-manifest.json");
  let cached = readJson(manifestPath);
  if (!isCachedRuntime(cached, target, dependencyFingerprint, archive)) {
    mkdirSync(generatedDir, { recursive: true });
    if (fetchPublishedRuntime({
      source: process.env.HUGAGENT_RUNTIME_SOURCE?.trim(),
      target,
      fingerprint: dependencyFingerprint,
      archivePath: archive,
      manifestPath,
    })) {
      cached = readJson(manifestPath);
    }
  }
  if (isCachedRuntime(cached, target, dependencyFingerprint, archive)) {
    console.log(
      `[desktop] Reusing offline runtime ${target}/${dependencyFingerprint.slice(0, 12)}`,
    );
    // Source can gain imports while dependency inputs stay unchanged.
    const probeRoot = mkdtempSync(join(tmpdir(), "desktop-runtime-probe-"));
    try {
      // The library the desktop shell unpacks the runtime with.
      tar.x({ file: archive, cwd: probeRoot, strict: true, sync: true });
      run(join(probeRoot, ...config.executable.split("/")), [
        join(desktopDir, "scripts", "runtime-smoke.py"),
        "--source-only", "--source", sourceRoot,
      ], { cwd: sourceRoot });
    } finally {
      rmSync(probeRoot, { recursive: true, force: true });
    }
    return cached;
  }

  assertPinnedUv(repoRoot);
  readAndValidateDesktopLock(repoRoot, target);
  const buildRoot = join(generatedDir, `.runtime-build-${target}`);
  const managedRoot = join(buildRoot, "managed");
  const runtimeRoot = join(buildRoot, "runtime");
  const pythonRoot = join(runtimeRoot, "python");
  const executable = join(runtimeRoot, ...config.executable.split("/"));
  const partialLayout = readJson(join(runtimeRoot, "runtime-layout.json"));
  const reusablePartial =
    partialLayout?.schema === 1 &&
    partialLayout.target === target &&
    partialLayout.dependency_fingerprint === dependencyFingerprint &&
    partialLayout.executable === config.executable &&
    existsSync(executable);

  if (reusablePartial) {
    console.log(`[desktop] Resuming validated ${target} runtime staging tree`);
  } else {
    rmSync(buildRoot, { recursive: true, force: true });
    mkdirSync(runtimeRoot, { recursive: true });

    console.log(`[desktop] Installing a private Python 3.11 runtime for ${target}`);
    run("uv", [
      "python",
      "install",
      "3.11",
      "--install-dir",
      managedRoot,
      "--no-bin",
    ], { cwd: repoRoot });
    const distributions = readdirSync(managedRoot, { withFileTypes: true }).filter(
      (entry) => entry.isDirectory() && entry.name.startsWith("cpython-3.11"),
    );
    if (distributions.length !== 1) {
      throw new Error(`Expected one managed CPython distribution, found ${distributions.length}`);
    }
    renameSync(join(managedRoot, distributions[0].name), pythonRoot);
    if (!existsSync(executable)) {
      throw new Error(`Managed Python executable is missing: ${executable}`);
    }

    console.log(`[desktop] Installing the locked ${target} dependency set`);
    run(
      "uv",
      [
        "pip",
        "sync",
        "--python",
        executable,
        "--break-system-packages",
        "--require-hashes",
        "--only-binary",
        ":all:",
        // AgentScope is pinned to a reviewed source commit; other packages require wheels.
        "--no-binary",
        "agentscope",
        join(repoRoot, config.lockFile),
      ],
      { cwd: repoRoot },
    );
  }
  run("uv", ["pip", "check", "--python", executable], { cwd: repoRoot });

  run(python.command, [
    ...python.prefix,
    join(desktopDir, "scripts", "install-native-tools.py"),
    "--manifest", join(desktopDir, "native-tools.json"),
    "--target", target,
    "--runtime", runtimeRoot,
    "--executable", config.executable,
    "--cache", join(generatedDir, "native-downloads"),
  ], { cwd: repoRoot });
  run(executable, [join(desktopDir, "scripts", "browser-runtime.py"), "--runtime", runtimeRoot, "--python", config.executable], { cwd: repoRoot });
  copyFileSync(join(desktopDir, "scripts", "browser-runtime.py"), join(runtimeRoot, "browser-runtime.py"));
  run(executable, [join(desktopDir, "scripts", "plugin-cli-runtime.py"),
    "--runtime", runtimeRoot, "--source", join(desktopDir, "plugin-clis")], { cwd: repoRoot });
  copyFileSync(join(desktopDir, "scripts", "plugin-cli-runtime.py"), join(runtimeRoot, "plugin-cli-runtime.py"));
  mkdirSync(join(runtimeRoot, "licenses"), { recursive: true });
  for (const name of ["OfficeCLI-LICENSE.txt", "Pandoc-COPYING.md", "Office-runtime-NOTICES.txt", "Git-Bash-NOTICES.txt"]) {
    copyFileSync(join(desktopDir, "licenses", name), join(runtimeRoot, "licenses", name));
  }
  if (existsSync(join(pythonRoot, "lib", "python3.11", "site-packages", "cua_driver"))) {
    // The macOS-only wheel carries neither the repository license nor the Rust notices.
    for (const name of ["Cua-Driver-LICENSE.md", "Cua-Driver-THIRD_PARTY_NOTICES.md"]) {
      copyFileSync(join(desktopDir, "licenses", name), join(runtimeRoot, "licenses", name));
    }
  }
  // Before the smoke tests, so they exercise the runtime that ships.
  for (const [label, bytes] of pruneRuntime(runtimeRoot)) {
    console.log(`[desktop] Pruned ${(bytes / 1e6).toFixed(1)} MB: ${label}`);
  }
  relocatePython(pythonRoot, [managedRoot, pythonRoot]);
  const nativeTools = readJson(join(runtimeRoot, "native-tools.json"));

  copyFileSync(
    join(repoRoot, "src/backend/core/workspace/sandbox/runner/runtime_tools.py"),
    join(runtimeRoot, "runtime_tools.py"),
  );
  const smokeTest = join(runtimeRoot, "runtime-smoke.py");
  copyFileSync(join(desktopDir, "scripts", "runtime-smoke.py"), smokeTest);
  const pythonVersion = capture(executable, ["-c", "import platform; print(platform.python_version())"]);
  const layout = {
    schema: 1,
    target,
    python_version: pythonVersion,
    dependency_fingerprint: dependencyFingerprint,
    executable: config.executable,
    smoke_test: "runtime-smoke.py",
    native_tools: nativeTools,
  };
  writeFileSync(
    join(runtimeRoot, "runtime-layout.json"),
    `${JSON.stringify(layout, null, 2)}\n`,
    "utf8",
  );
  run(executable, [smokeTest, "--source", sourceRoot], { cwd: sourceRoot });
  if (target.startsWith("darwin-")) {
    signMacRuntime(runtimeRoot);
    // Catch Hardened Runtime library-validation failures in native Python wheels.
    run(executable, [smokeTest, "--source", sourceRoot], { cwd: sourceRoot });
  }
  // After the last smoke test, which writes bytecode of its own.
  pruneBytecodeCaches(pythonRoot);
  run(executable, [join(desktopDir, "scripts", "compile-startup-modules.py"),
    "--runtime", runtimeRoot, "--source", sourceRoot], { cwd: sourceRoot, env: { PYTHONDONTWRITEBYTECODE: "1" } });

  rmSync(archive, { force: true });
  run("uv", [
    "run", "--no-project", "--python", "3.11", "--with", ZSTANDARD, "python",
    join(desktopDir, "scripts", "create-runtime-archive.py"),
    "--source", runtimeRoot, "--output", archive,
  ], { cwd: repoRoot });
  const manifest = {
    ...layout,
    archive: basename(archive),
    archive_sha256: hashFileIfExists(archive),
    archive_size: statSync(archive).size,
    unpacked_size: treeSize(runtimeRoot),
  };
  writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
  rmSync(buildRoot, { recursive: true, force: true });
  console.log(
    `[desktop] Offline runtime ready: ${target}, ${(manifest.archive_size / 1048576).toFixed(1)} MiB`,
  );
  return manifest;
}

function isCachedRuntime(cached, target, dependencyFingerprint, archive) {
  return (
    cached?.schema === 1 &&
    cached.target === target &&
    cached.dependency_fingerprint === dependencyFingerprint &&
    cached.archive_sha256 === hashFileIfExists(archive)
  );
}

function capture(command, args) {
  const result = spawnSync(command, args, { encoding: "utf8", shell: false });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(result.stderr || `${command} failed`);
  return result.stdout.trim();
}

function readJson(path) {
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    return null;
  }
}

function hashFileIfExists(path) {
  return existsSync(path) ? hashFile(path) : null;
}
