// electron-builder configuration for every desktop target.
// Inputs (set by scripts/build-desktop.mjs): the JX_* brand values, resolved by the same
// src/main/config/brand.ts the bundle is built from (name, app id, URL scheme, Linux package name), HUGAGENT_DESKTOP_BUNDLE
// (full | thin | update), and optionally a build variant that overrides the Linux packaging.
// With the default brand, product name, identifier, protocol, install location and artifact names
// are unchanged from 1.0.x so installed users see no difference and their updater finds the new packages.
"use strict";

const path = require("node:path");
const { resolveBrand } = require("./src/main/config/brand.ts");

const desktopDir = __dirname;
const brand = resolveBrand({ appVersion: require("./package.json").version });
const brandName = brand.name;
// build/nsis reads these at compile time ($%NAME%): electron-builder passes its environment to makensis.
// The publisher key of 1.0.x is the second label of the identifier (com.hugagent.desktop → hugagent).
process.env.HUGAGENT_NSIS_PROTOCOL = brand.protocolScheme;
process.env.HUGAGENT_NSIS_MANUFACTURER = brand.appIdentifier.split(".")[1];
/** Desktop executable and Linux .deb package name (hugagent-desktop for the default brand). */
const desktopBinary = `${brand.packageName}-desktop`;
process.env.HUGAGENT_NSIS_MAIN_BINARY = desktopBinary;
const flavor = process.env.HUGAGENT_DESKTOP_BUNDLE || "full";
if (!["full", "thin", "update"].includes(flavor)) throw new Error(`Unknown desktop bundle flavor: ${flavor}`);

/** Architecture spelling in artifact names (unchanged from 1.0.x), per artifact type. */
const artifactArch = {
  mac: { x64: "x64", arm64: "aarch64" },
  linux: { x64: "amd64", arm64: "arm64" },
};
const arch = process.arch;
const slim = flavor === "update" ? "-update" : "";
const variant = null;
const productName = variant?.productName ?? brandName;

const generated = (name) => path.join(desktopDir, "generated", name);

/** Packaged resources: web app, shell pages, offline payloads, build metadata and the native module. */
const extraResources = [
  { from: path.join(desktopDir, "..", "src", "frontend", "dist"), to: "web" },
  { from: path.join(desktopDir, "shared"), to: "shared" },
  // The tray reads its icon at run time (iconDirs in app/bootstrap.ts); the executable's own icon does not cover it.
  { from: path.join(desktopDir, "build", "icons"), to: "icons", filter: ["*.ico", "*.png"] },
  { from: generated("server-ce.zip"), to: "server-ce.zip" },
  { from: generated("server-ce/desktop-bundle.json"), to: "server-ce-manifest.json" },
  {
    from: flavor === "update" ? generated("update/runtime-core.tar.gz") : generated("runtime-core.tar.gz"),
    to: "runtime-core.tar.gz",
  },
  { from: generated("runtime-manifest.json"), to: "runtime-manifest.json" },
  { from: generated("bundle-flavor.json"), to: "bundle-flavor.json" },
  { from: path.join(desktopDir, "native", "dist", "hugagent_native.node"), to: "native/hugagent_native.node" },
];

module.exports = {
  appId: brand.appIdentifier,
  productName,
  copyright: "",
  asar: true,
  compression: "normal",
  directories: { output: flavor === "update" ? "release-update" : "release", buildResources: "build" },
  // esbuild bundles every dependency into dist/.
  files: ["dist/**/*", "!dist/**/*.map", "package.json", "!node_modules/**/*"],
  // Chromium's own strings, in the languages the shell speaks (zh-TW users get its Chinese UI).
  // macOS names them zh_CN.lproj, the other platforms zh-CN.pak.
  electronLanguages: ["en-US", "zh-CN", "zh_CN", "zh-TW", "zh_TW"],
  extraResources,
  protocols: [{ name: `${brandName} desktop authentication`, schemes: [brand.protocolScheme] }],
  publish: null,
  // makensis 3.12: installer.nsi needs its Win\COM.nsh definitions.
  toolsets: { nsis: "1.2.1" },

  win: {
    target: [{ target: "nsis", arch: ["x64"] }],
    icon: "build/icons/icon.ico",
    executableName: desktopBinary,
    artifactName: `\${productName}_\${version}_x64${slim}-setup.\${ext}`,
  },
  nsis: {
    // Custom wizard (build/nsis/installer.nsi): same pages as 1.0.x, SimpChinese + English
    // without a selector, per-user %LOCALAPPDATA%\<product>, /P /R /UPDATE /ARGS, hooks.
    script: "build/nsis/installer.nsi",
    include: "build/nsis/defines.nsh",
    oneClick: false,
    perMachine: false,
    installerIcon: "build/icons/icon.ico",
    uninstallerIcon: "build/icons/icon.ico",
    installerLanguages: ["zh_CN", "en_US"],
    multiLanguageInstaller: true,
    displayLanguageSelector: false,
    unicode: true,
    differentialPackage: false,
  },

  mac: {
    // The update flavor only needs the .app for HugAgentOS-update.app.tar.gz.
    target: flavor === "update" ? [{ target: "dir", arch: [arch] }]
      : [{ target: "dmg", arch: [arch] }, { target: "dir", arch: [arch] }],
    icon: "build/icons/icon.icns",
    minimumSystemVersion: "12.0",
    hardenedRuntime: true,
    entitlements: "build/macos/entitlements.mac.plist",
    entitlementsInherit: "build/macos/entitlements.mac.inherit.plist",
    // Signing + notarization run in scripts/electron-builder-hooks.cjs with the macos-signing.mjs
    // policy (developer-id / self-signed / local ad-hoc). "-" only routes electron-builder to it.
    identity: "-",
    sign: "scripts/electron-builder-hooks.cjs",
    notarize: false,
    extendInfo: {
      NSMicrophoneUsageDescription:
        `${brand.productName} uses the microphone only when you start voice input, to convert your speech into editable text.`,
    },
    artifactName: `\${productName}_\${version}_${artifactArch.mac[arch] || arch}${slim}.\${ext}`,
  },
  dmg: {
    // DMG layout unchanged from 1.0.x (window 660×400, app 180,170, Applications 480,170).
    window: { width: 660, height: 400 },
    contents: [
      { x: 180, y: 170, type: "file" },
      { x: 480, y: 170, type: "link", path: "/Applications" },
    ],
    sign: false,
    writeUpdateInfo: false,
  },

  linux: variant?.linux ?? {
    target: flavor === "update" ? [{ target: "AppImage", arch: [arch] }]
      : [{ target: "AppImage", arch: [arch] }, { target: "deb", arch: [arch] }],
    icon: "build/icons/icon.png",
    category: "Office",
    executableName: desktopBinary,
    maintainer: `${brandName} Team`,
    artifactName: `\${productName}_\${version}_${artifactArch.linux[arch] || arch}${slim}.\${ext}`,
  },
  deb: variant?.deb ?? { packageName: desktopBinary, priority: "optional" },
};
