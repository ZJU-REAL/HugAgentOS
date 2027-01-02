import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";

export const DESKTOP_RUNTIME_INPUT_FILES = Object.freeze([
  "desktop/native-tools.json",
  "desktop/licenses/OfficeCLI-LICENSE.txt",
  "desktop/licenses/Pandoc-COPYING.md",
  "desktop/licenses/Office-runtime-NOTICES.txt",
  "desktop/licenses/Git-Bash-NOTICES.txt",
  "desktop/licenses/Cua-Driver-LICENSE.md",
  "desktop/licenses/Cua-Driver-THIRD_PARTY_NOTICES.md",
  "desktop/scripts/build-runtime.mjs",
  "desktop/scripts/process-utils.mjs",
  "desktop/scripts/prune-runtime.mjs",
  "desktop/scripts/relocate-python.mjs",
  "desktop/scripts/macos-runtime-signing.mjs",
  "desktop/scripts/node-jit.entitlements.plist",
  "desktop/scripts/officecli-jit.entitlements.plist",
  "desktop/scripts/python-self-signed.entitlements.plist",
  "desktop/scripts/libreoffice-jit.entitlements.plist",
  "desktop/scripts/libreoffice-self-signed.entitlements.plist",
  "desktop/scripts/macos-signing.mjs",
  "desktop/scripts/desktop-dependencies.mjs",
  "desktop/scripts/install-native-tools.py",
  "desktop/scripts/runtime-smoke.py",
  "desktop/scripts/compile-startup-modules.py",
  "desktop/scripts/browser-runtime.py",
  "desktop/scripts/render-relay.py",
  "desktop/scripts/plugin-cli-runtime.py",
  "desktop/plugin-clis/package.json",
  "desktop/plugin-clis/package-lock.json",
  "src/backend/core/workspace/sandbox/runner/runtime_tools.py",
  "desktop/scripts/create-runtime-archive.py",
]);

export const DESKTOP_REQUIREMENTS_FILE = "desktop/requirements-desktop.txt";
const MACOS_DESKTOP_OVERRIDES_FILE =
  "desktop/requirements-desktop-macos-overrides.txt";
export const DESKTOP_LOCK_INPUT_MARKER = "# input-sha256: ";

export const DESKTOP_TARGETS = Object.freeze({
  "windows-x86_64": Object.freeze({
    node: "win32-x64",
    lockFile: "desktop/requirements-desktop-windows-py311.lock",
    pythonPlatform: "x86_64-pc-windows-msvc",
    label: "CPython 3.11 on Windows x86_64",
    executable: "python/python.exe",
  }),
  "darwin-aarch64": Object.freeze({
    node: "darwin-arm64",
    lockFile: "desktop/requirements-desktop-macos-aarch64-py311.lock",
    pythonPlatform: "aarch64-apple-darwin",
    label: "CPython 3.11 on macOS Apple Silicon",
    executable: "python/bin/python3.11",
    overridesFile: MACOS_DESKTOP_OVERRIDES_FILE,
  }),
  "darwin-x86_64": Object.freeze({
    node: "darwin-x64",
    lockFile: "desktop/requirements-desktop-macos-x86_64-py311.lock",
    pythonPlatform: "x86_64-apple-darwin",
    label: "CPython 3.11 on macOS Intel",
    executable: "python/bin/python3.11",
    overridesFile: MACOS_DESKTOP_OVERRIDES_FILE,
  }),
  "linux-x86_64": Object.freeze({
    node: "linux-x64",
    lockFile: "desktop/requirements-desktop-linux-x86_64-py311.lock",
    pythonPlatform: "x86_64-unknown-linux-gnu",
    label: "CPython 3.11 on Linux x86_64",
    executable: "python/bin/python3.11",
  }),
  "linux-aarch64": Object.freeze({
    node: "linux-arm64",
    lockFile: "desktop/requirements-desktop-linux-aarch64-py311.lock",
    // onnxruntime (via markitdown/magika) first publishes aarch64 wheels at
    // manylinux_2_28. UOS 1070 provides glibc 2.28, so this is both the oldest
    // resolvable dependency baseline and the exact supported system floor.
    pythonPlatform: "aarch64-manylinux_2_28",
    label: "CPython 3.11 on Linux aarch64 (UOS 1070 / manylinux 2.28)",
    executable: "python/bin/python3.11",
  }),
});

function readNormalizedText(path) {
  return readFileSync(path, "utf8").replaceAll("\r\n", "\n");
}

/**
 * The target of this machine. The offline runtime is a native payload, so packages are only
 * built for the operating system and CPU they are built on.
 */
export function currentDesktopTarget(platform = process.platform, arch = process.arch) {
  const target = Object.keys(DESKTOP_TARGETS).find((name) => DESKTOP_TARGETS[name].node === `${platform}-${arch}`);
  if (!target) throw new Error(`Unsupported desktop release target: ${platform}/${arch}`);
  return target;
}

export function desktopTargetConfig(target) {
  const config = DESKTOP_TARGETS[target];
  if (!config) throw new Error(`Unknown desktop target: ${target}`);
  return config;
}

function targetInputFiles(target) {
  const config = desktopTargetConfig(target);
  return [DESKTOP_REQUIREMENTS_FILE, config.overridesFile].filter(Boolean);
}

export function desktopTargetInputHash(root, target) {
  const hash = createHash("sha256");
  hash.update("desktop-lock-input-v2\0");
  for (const file of targetInputFiles(target)) {
    hash.update(file);
    hash.update("\0");
    hash.update(readNormalizedText(join(root, file)));
    hash.update("\0");
  }
  return hash.digest("hex");
}

export function pinnedUvVersion(root) {
  const pin = readNormalizedText(join(root, DESKTOP_REQUIREMENTS_FILE)).match(/^uv==([^\s#]+)$/m);
  if (!pin) throw new Error(`${DESKTOP_REQUIREMENTS_FILE} must pin uv with uv==<version>`);
  return pin[1];
}

// uv resolves `uv python install 3.11` to a patch release from its own
// catalog. The uv pin is a fingerprint input, so enforcing it here keeps the
// bundled CPython from changing while the fingerprint stays the same.
export function assertPinnedUv(root, runner = spawnSync) {
  const expected = pinnedUvVersion(root);
  const result = runner("uv", ["--version"], { encoding: "utf8", shell: false });
  const actual = result.status === 0 ? result.stdout.match(/^uv (\S+)/)?.[1] : null;
  if (actual !== expected) {
    throw new Error(
      `uv ${expected} is required on the release builder (found ${actual ?? "none"}). ` +
        "End users do not need uv.",
    );
  }
}

export function readAndValidateDesktopLock(root, target) {
  const config = desktopTargetConfig(target);
  const lock = readNormalizedText(join(root, config.lockFile));
  const marker = lock
    .split(/\r?\n/, 8)
    .find((line) => line.startsWith(DESKTOP_LOCK_INPUT_MARKER));
  const expected = desktopTargetInputHash(root, target);
  const actual = marker?.slice(DESKTOP_LOCK_INPUT_MARKER.length).trim();
  if (actual !== expected) {
    throw new Error(
      `${config.lockFile} is stale; run ` +
        "`npm --prefix desktop run lock:desktop`.",
    );
  }
  return lock;
}

export function desktopDependencyFingerprint(
  root,
  target = currentDesktopTarget(),
  env = process.env,
) {
  const config = desktopTargetConfig(target);
  const lock = readAndValidateDesktopLock(root, target);
  const hash = createHash("sha256");
  hash.update("desktop-dependencies-v3\0");
  if (target.startsWith("darwin-")) {
    // Rebuild and reactivate the runtime when its signing mode or identity changes.
    const mode = env.HUGAGENT_MACOS_SIGNING_MODE?.trim() || "developer-id";
    const identity = env.APPLE_SIGNING_IDENTITY?.trim() || "-";
    hash.update(mode);
    hash.update("\0");
    hash.update(mode === "self-signed" ? identity.toUpperCase() : identity);
    hash.update("\0");
    hash.update(mode === "self-signed" ? "" : env.APPLE_TEAM_ID?.trim() || "");
    hash.update("\0");
  }
  hash.update(target);
  hash.update("\0");
  for (const file of targetInputFiles(target)) {
    hash.update(file);
    hash.update("\0");
    hash.update(readNormalizedText(join(root, file)));
    hash.update("\0");
  }
  for (const file of DESKTOP_RUNTIME_INPUT_FILES) {
    hash.update(file);
    hash.update("\0");
    hash.update(readNormalizedText(join(root, file)));
    hash.update("\0");
  }
  hash.update(config.lockFile);
  hash.update("\0");
  hash.update(lock);
  return hash.digest("hex");
}
