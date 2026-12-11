import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const SEMVER = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/;

function readJson(path) {
  return JSON.parse(readFileSync(path, "utf8"));
}

function writeJson(path, value) {
  writeFileSync(path, `${JSON.stringify(value, null, 2)}\n`, "utf8");
}

const CARGO_LOCK_PACKAGE = /(\[\[package\]\]\r?\nname = "hugagent-native"\r?\nversion = ")([^"]+)("\r?\n)/;

/**
 * Version sources of the Electron desktop: package.json, package-lock.json and the native
 * module's Cargo manifest (plus Cargo.lock when it is committed).
 */
function readDesktopVersions(desktopDir) {
  const packageJson = readJson(join(desktopDir, "package.json"));
  const packageLock = readJson(join(desktopDir, "package-lock.json"));
  const versions = {
    package: packageJson.version,
    packageLock: packageLock.version,
    packageLockRoot: packageLock.packages?.[""]?.version,
  };
  const cargoToml = join(desktopDir, "native", "Cargo.toml");
  if (existsSync(cargoToml)) {
    versions.nativeCargo = readFileSync(cargoToml, "utf8").match(/^\[package\][\s\S]*?^version\s*=\s*"([^"]+)"/m)?.[1];
  }
  const cargoLock = join(desktopDir, "native", "Cargo.lock");
  if (existsSync(cargoLock)) {
    versions.nativeCargoLock = readFileSync(cargoLock, "utf8").match(CARGO_LOCK_PACKAGE)?.[2];
  }
  return versions;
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

export function validateDesktopReleaseTag(desktopDir, releaseTag) {
  const version = readDesktopVersion(desktopDir);
  const expectedTag = `desktop-v${version}`;
  if (releaseTag !== expectedTag) {
    throw new Error(
      `Desktop release tag mismatch: received=${releaseTag || "missing"}, expected=${expectedTag}`,
    );
  }
  return { version, expectedTag };
}

export function resolveDesktopReleaseTag(desktopDir, releaseTag) {
  const version = readDesktopVersion(desktopDir);
  const expectedTag = `desktop-v${version}`;
  if (releaseTag) {
    return validateDesktopReleaseTag(desktopDir, releaseTag);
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
  if (packageLock.packages?.[""]) {
    packageLock.packages[""].version = version;
  }
  writeJson(packageLockPath, packageLock);

  const cargoPath = join(desktopDir, "native", "Cargo.toml");
  if (existsSync(cargoPath)) {
    const cargoToml = readFileSync(cargoPath, "utf8").replace(
      /(^\[package\][\s\S]*?^version\s*=\s*")[^"]+(".*$)/m,
      `$1${version}$2`,
    );
    writeFileSync(cargoPath, cargoToml, "utf8");
  }
  const cargoLockPath = join(desktopDir, "native", "Cargo.lock");
  if (existsSync(cargoLockPath)) {
    writeFileSync(cargoLockPath, readFileSync(cargoLockPath, "utf8").replace(CARGO_LOCK_PACKAGE, `$1${version}$3`), "utf8");
  }

  return readDesktopVersion(desktopDir);
}
