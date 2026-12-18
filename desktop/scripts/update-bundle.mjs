import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// The slim update package is the full desktop build with an empty runtime placeholder
// (electron-builder.config.cjs swaps generated/update/runtime-core.tar.gz in for
// HUGAGENT_DESKTOP_BUNDLE=update and writes to release-update/). Clients download the
// runtime named in runtime-manifest.json only when its dependency fingerprint is new to them.

/** Insert `-update` so publishing, downloads and installers tell the packages apart. */
export function slimArtifactName(name) {
  const rules = [
    [/^(.*)(-setup\.exe(?:\.sig)?)$/, "$1-update$2"],
    [/^(.*)(\.app\.tar\.gz(?:\.sig)?)$/, "$1-update$2"],
    [/^(.*)(\.AppImage(?:\.sig)?)$/, "$1-update$2"],
    [/^(.*)(\.deb(?:\.sig)?)$/, "$1-update$2"],
  ];
  for (const [pattern, replacement] of rules) {
    if (pattern.test(name)) return name.replace(pattern, replacement);
  }
  return null;
}

/** True for a slim package or signature name produced by `slimArtifactName`. */
export const isSlimArtifact = (name) => /-update[-_.]/.test(name);

/** Checks that a full build prepared generated/ and writes the empty runtime placeholder. */
export function writeUpdateBundleInputs(desktopDir) {
  const generated = join(desktopDir, "generated");
  for (const name of ["runtime-core.tar.gz", "runtime-manifest.json", "server-ce.zip", "bundle-flavor.json"]) {
    if (!existsSync(join(generated, name))) {
      throw new Error(`generated/${name} is missing; run the full build before the update package`);
    }
  }
  mkdirSync(join(generated, "update"), { recursive: true });
  const placeholder = join(generated, "update", "runtime-core.tar.gz");
  writeFileSync(placeholder, "");
  return placeholder;
}
