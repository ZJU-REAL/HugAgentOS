import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const SEMVER = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/;

function readJson(path) {
  return JSON.parse(readFileSync(path, "utf8"));
}

function writeJson(path, value) {
  writeFileSync(path, `${JSON.stringify(value, null, 2)}\n`, "utf8");
}

const CARGO_TOML_VERSION = /(^\[package\][\s\S]*?^version\s*=\s*")([^"]+)(")/m;
const CARGO_LOCK_PACKAGE = /(\[\[package\]\]\r?\nname = "hugagent-native"\r?\nversion = ")([^"]+)("\r?\n)/;

/**
 * Version sources of the Electron desktop: package.json, package-lock.json and the native
 * module's Cargo manifest and lock file.
 */
function readDesktopVersions(desktopDir) {
  const packageJson = readJson(join(desktopDir, "package.json"));
  const packageLock = readJson(join(desktopDir, "package-lock.json"));
  const native = (file) => readFileSync(join(desktopDir, "native", file), "utf8");
  return {
    package: packageJson.version,
    packageLock: packageLock.version,
    packageLockRoot: packageLock.packages?.[""]?.version,
    nativeCargo: native("Cargo.toml").match(CARGO_TOML_VERSION)?.[2],
    nativeCargoLock: native("Cargo.lock").match(CARGO_LOCK_PACKAGE)?.[2],
  };
}

export function readDesktopVersion(desktopDir) {
  const versions = readDesktopVersions(desktopDir);
  const version = versions.package;

  if (
    !version ||
    !SEMVER.test(version) ||
    Object.values(versions).some((candidate) => candidate !== version)
  ) {
    throw new Error(
      `Desktop version mismatch: ${Object.entries(versions)
        .map(([name, value]) => `${name}=${value || "missing"}`)
        .join(", ")}. Run: npm --prefix desktop run version:desktop -- <X.Y.Z>`,
    );
  }

  return version;
}

/** The tag this version is released under; an explicit `releaseTag` must equal it. */
export function resolveDesktopReleaseTag(desktopDir, releaseTag) {
  const version = readDesktopVersion(desktopDir);
  const expectedTag = `desktop-v${version}`;
  if (releaseTag && releaseTag !== expectedTag) {
    throw new Error(`Desktop release tag mismatch: received=${releaseTag}, expected=${expectedTag}`);
  }
  return { version, expectedTag };
}

export function setDesktopVersion(desktopDir, version) {
  if (!SEMVER.test(version || "")) {
    throw new Error(`Invalid desktop version: ${version || "missing"}`);
  }

  const packagePath = join(desktopDir, "package.json");
  const packageJson = readJson(packagePath);
  packageJson.version = version;
  writeJson(packagePath, packageJson);

  const packageLockPath = join(desktopDir, "package-lock.json");
  const packageLock = readJson(packageLockPath);
  packageLock.version = version;
  packageLock.packages[""].version = version;
  writeJson(packageLockPath, packageLock);

  for (const [file, pattern] of [["Cargo.toml", CARGO_TOML_VERSION], ["Cargo.lock", CARGO_LOCK_PACKAGE]]) {
    const path = join(desktopDir, "native", file);
    writeFileSync(path, readFileSync(path, "utf8").replace(pattern, `$1${version}$3`), "utf8");
  }

  return readDesktopVersion(desktopDir);
}
