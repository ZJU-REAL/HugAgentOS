// Desktop build: prepare-bundle → esbuild (bundle-main.mjs) → native module → electron-builder
// → updater artifacts (.app.tar.gz) and minisign signatures.
//
//   node scripts/build-desktop.mjs <full|thin|update> [--hybrid-only] [--uos] [--arch <a>] [--dir]
//
// full: offline runtime included. thin: no runtime (remote-only). update: the full build with an
// empty runtime placeholder and `-update` artifact names; reuses generated/ of a full build.
import { copyFileSync, existsSync, mkdirSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { assertMacosSigning } from "./macos-signing.mjs";
import { validateDesktopBuildTarget } from "./desktop-build-target.mjs";
import { resolveHybridOnly } from "./desktop-hybrid-only.mjs";
import { readDesktopVersion } from "./desktop-version.mjs";
import { writeSignature } from "./minisign.mjs";
import { findPython, run } from "./process-utils.mjs";
import { slimArtifactName, writeUpdateBundleInputs } from "./update-bundle.mjs";

const desktopDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const flavor = process.argv[2] || "full";
if (!["full", "thin", "update"].includes(flavor)) throw new Error(`Unknown desktop bundle flavor: ${flavor}`);
const args = process.argv.slice(3);
const uos = args.includes("--uos");
const directoryOnly = args.includes("--dir");
const hybridOnly = resolveHybridOnly(args, process.env);
if (hybridOnly && flavor === "thin") throw new Error("--hybrid-only needs the offline runtime; use full or update.");
const builderArgs = args.filter((arg) => !["--hybrid-only", "--uos", "--dir"].includes(arg));
const target = validateDesktopBuildTarget(builderArgs);
if (uos && target !== "linux-aarch64" && flavor !== "thin") {
  throw new Error("The UOS package must be built on a native Linux aarch64 machine (thin builds excepted).");
}
assertMacosSigning();
const version = readDesktopVersion(desktopDir);
const release = process.env.HUGAGENT_RELEASE_BUILD === "1" || Boolean(process.env.CI && process.env.CI !== "false");

const env = {
  ...process.env,
  HUGAGENT_DESKTOP_BUNDLE: flavor,
  ...(uos ? { HUGAGENT_DESKTOP_UOS: "1" } : {}),
  ...(hybridOnly ? { JX_DESKTOP_HYBRID_ONLY: "1" } : {}),
};
const node = (script, scriptArgs = [], options = {}) =>
  run(process.execPath, [join(desktopDir, script), ...scriptArgs], { cwd: desktopDir, env, ...options });
const generated = join(desktopDir, "generated");

// 1. Resources: the web app, CE payload and runtime (prepare-bundle.mjs, unchanged).
if (flavor === "update") {
  writeUpdateBundleInputs(desktopDir);
} else {
  node("scripts/prepare-bundle.mjs", builderArgs, { env: { ...env, HUGAGENT_DESKTOP_BUNDLE: flavor } });
  const brand = Object.fromEntries(Object.entries(process.env).filter(([key]) => key.startsWith("JX_")));
  mkdirSync(generated, { recursive: true });
  writeFileSync(join(generated, "bundle-flavor.json"),
    `${JSON.stringify({ schema: 1, flavor, target: flavor === "thin" ? "unsupported" : target, hybrid_only: hybridOnly, uos }, null, 2)}\n`);
  writeFileSync(join(generated, "brand.json"),
    `${JSON.stringify({ ...brand, ...(hybridOnly ? { JX_DESKTOP_HYBRID_ONLY: "1" } : {}) }, null, 2)}\n`);
}

// 2. Main process and preload (JX_* brand constants are injected by esbuild define).
node("scripts/bundle-main.mjs");

// 3. Native module (desktop/native).
buildNative();

// 4. Installers.
const output = join(desktopDir, flavor === "update" ? "release-update" : "release");
rmSync(output, { recursive: true, force: true });
const platformFlag = { darwin: "--mac", win32: "--win", linux: "--linux" }[process.platform];
if (process.platform === "win32" && !directoryOnly && !env.ELECTRON_BUILDER_NSIS_DIR) {
  const require = createRequire(import.meta.url);
  const { getMakeNsisPath } = require("app-builder-lib/out/toolsets/windows.js");
  const { toolsets } = require("../electron-builder.config.cjs");
  const compiler = await getMakeNsisPath(toolsets.nsis);
  // The batch entry point strips quotes from NSIS -X arguments on Windows.
  const nativeNsisDir = join(dirname(compiler.path), "windows");
  if (existsSync(join(nativeNsisDir, "Bin", "makensis.exe"))) {
    env.ELECTRON_BUILDER_NSIS_DIR = nativeNsisDir;
  }
}
node("node_modules/electron-builder/cli.js", [
  "--config", "electron-builder.config.cjs", platformFlag, ...(directoryOnly ? ["--dir"] : []),
  `--${process.arch}`, "--publish", "never",
]);

// 5. Updater artifacts and their minisign signatures (the format installed clients verify).
if (!directoryOnly) {
  const updaters = updaterArtifacts();
  if (process.env.HUGAGENT_UPDATER_PRIVATE_KEY || process.env.HUGAGENT_UPDATER_PRIVATE_KEY_PATH) {
    for (const file of updaters) console.log(`[desktop] Signed ${await writeSignature(file)}`);
  } else if (release) {
    throw new Error("Release builds must sign updater artifacts: set HUGAGENT_UPDATER_PRIVATE_KEY.");
  } else {
    console.log("[desktop] HUGAGENT_UPDATER_PRIVATE_KEY is not set; updater artifacts are unsigned (local build).");
  }
  console.log(`[desktop] ${flavor} packages ready in ${output}`);
}

function buildNative() {
  const nativeDir = join(desktopDir, "native");
  if (existsSync(join(nativeDir, "build.mjs"))) {
    node("native/build.mjs");
  } else if (existsSync(join(nativeDir, "Cargo.toml"))) {
    run("cargo", ["build", "--release", "--manifest-path", join(nativeDir, "Cargo.toml")], { cwd: nativeDir, env });
    const library = { darwin: "libhugagent_native.dylib", win32: "hugagent_native.dll", linux: "libhugagent_native.so" }[process.platform];
    mkdirSync(join(nativeDir, "dist"), { recursive: true });
    copyFileSync(join(nativeDir, "target", "release", library), join(nativeDir, "dist", "hugagent_native.node"));
  } else if (process.env.HUGAGENT_SKIP_NATIVE === "1" && !release) {
    console.warn("[desktop] HUGAGENT_SKIP_NATIVE=1: packaging without hugagent_native.node (local test only; " +
      "credentials, Job Objects and the Windows process scan will not work).");
    return;
  } else {
    throw new Error("desktop/native is missing, so hugagent_native.node (credential store, Windows Job Object, " +
      "process scan) cannot be built. Restore desktop/native, or set " +
      "HUGAGENT_SKIP_NATIVE=1 for a local test build.");
  }
  if (!existsSync(join(nativeDir, "dist", "hugagent_native.node"))) {
    throw new Error("The native build did not produce native/dist/hugagent_native.node.");
  }
}

/** The files the update manifest points at: setup.exe, .app.tar.gz, AppImage or the UOS deb. */
function updaterArtifacts() {
  const names = readdirSync(output);
  const pick = (pattern) => names.filter((name) => pattern.test(name)).map((name) => join(output, name));
  if (process.platform === "win32") return pick(/-setup\.exe$/);
  if (process.platform === "linux") return pick(uos ? /\.deb$/ : /\.AppImage$/);
  const macDir = names.find((name) => /^mac(-|$)/.test(name));
  const appDir = macDir && join(output, macDir);
  const app = appDir && readdirSync(appDir).find((name) => name.endsWith(".app"));
  if (!app) throw new Error(`No .app was produced in ${output}`);
  const python = findPython("create the macOS update archive");
  // Named like the dmg so the two macOS release jobs do not overwrite each other's archive.
  const macArch = process.arch === "arm64" ? "aarch64" : "x64";
  const archive = join(output, `${app.slice(0, -".app".length)}_${version}_${macArch}.app.tar.gz`);
  run(python.command, [...python.prefix, join(desktopDir, "scripts", "create-macos-update.py"), "--app", join(appDir, app),
    "--output", archive, "--version", version], { cwd: desktopDir });
  if (flavor !== "update") return [archive];
  const slim = join(output, slimArtifactName(archive.slice(output.length + 1)));
  renameSync(archive, slim);
  return [slim];
}
