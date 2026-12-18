// electron-builder `mac.sign` hook: macOS code signing with the existing policy of
// scripts/macos-signing.mjs (developer-id / self-signed; ad-hoc only for local tests), then
// notarization with @electron/notarize for Developer ID release builds. The config sets
// mac.identity "-" only so electron-builder reaches this hook; its own identity lookup would
// reject the untrusted certificate the self-signed release mode uses on purpose.
"use strict";

const path = require("node:path");

async function signMac(app) {
  const { macosSigningPolicy } = await import("./macos-signing.mjs");
  const policy = macosSigningPolicy(process.env, "darwin");
  if (!policy) return;
  const build = path.join(__dirname, "..", "build", "macos");
  const { appId } = require("../electron-builder.config.cjs");
  const selfSigned = policy.mode === "self-signed";
  const entitlementSuffix = selfSigned ? ".self-signed.plist" : ".plist";
  const { signAsync } = require("@electron/osx-sign");
  console.log(`[desktop] Signing ${path.basename(app)} (${policy.mode})`);
  await signAsync({
    app,
    platform: "darwin",
    type: "distribution",
    identity: policy.identity,
    identityValidation: false,
    preAutoEntitlements: false,
    strictVerify: policy.identity !== "-",
    ...(selfSigned ? { timestamp: "none" } : {}),
    // The enclosing bundle signature seals these data files. Only nested code needs its own signature.
    ignore: (file) => {
      const relative = path.relative(app, file);
      return relative.startsWith("Contents/Resources/web/") ||
        relative.startsWith("Contents/Resources/shared/") ||
        relative.endsWith(".pak") ||
        /^(Contents\/Resources\/)(server-ce\.zip|runtime-core\.tar\.gz|[^/]+\.json)$/.test(relative);
    },
    optionsForFile: (file) => ({
      hardenedRuntime: policy.identity !== "-",
      ...(selfSigned && file === app ? {
        requirements: `=designated => identifier ${JSON.stringify(appId)} and certificate leaf = H"${policy.certificateSha1}"`,
      } : {}),
      entitlements: path.join(build, (file === app ? "entitlements.mac" : "entitlements.mac.inherit") + entitlementSuffix),
    }),
  });
  if (policy.mode !== "developer-id" || !policy.release) return;
  const { notarize } = await import("@electron/notarize");
  const env = process.env;
  const credentials = env.APPLE_API_KEY && env.APPLE_API_ISSUER && env.APPLE_API_KEY_PATH
    ? { appleApiKey: env.APPLE_API_KEY_PATH, appleApiKeyId: env.APPLE_API_KEY, appleApiIssuer: env.APPLE_API_ISSUER }
    : { appleId: env.APPLE_ID, appleIdPassword: env.APPLE_PASSWORD, teamId: env.APPLE_TEAM_ID };
  console.log("[desktop] Notarizing with Apple (credentials are not printed)");
  await notarize({ appPath: app, ...credentials });
}

/** electron-builder calls this with @electron/osx-sign options; only `app` is used. */
exports.sign = async function sign(options) {
  await signMac(options.app);
};
