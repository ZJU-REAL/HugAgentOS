import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// The slim update package is the full desktop build with an empty runtime placeholder
// (electron-builder.config.cjs swaps generated/update/runtime-core.tar.gz in for
// HUGAGENT_DESKTOP_BUNDLE=update and writes to release-update/). Clients download the
// runtime named in runtime-manifest.json only when its dependency fingerprint is new to them.

/** Insert `-update` so publishing, downloads and installers tell the packages apart. */
export function slimArtifactName(name) {
  const parts = /^(.*?)((?:-setup\.exe|\.app\.tar\.gz|\.AppImage|\.deb)(?:\.sig)?)$/.exec(name);
  return parts && `${parts[1]}-update${parts[2]}`;
}

/** True for a slim package or signature name produced by `slimArtifactName`. */
export const isSlimArtifact = (name) => /-update[-_.]/.test(name);

/**
 * Checks that generated/ comes from the full build of this same package and writes the empty
 * runtime placeholder. A leftover of another version or variant would ship an update whose
 * application and local server do not belong together.
 */
export function writeUpdateBundleInputs(desktopDir, { version, target, hybridOnly, uos }) {
  const generated = join(desktopDir, "generated");
  for (const name of ["runtime-core.tar.gz", "runtime-manifest.json", "server-ce.zip", "server-ce/desktop-bundle.json", "bundle-flavor.json"]) {
    if (!existsSync(join(generated, name))) {
      throw new Error(`generated/${name} is missing; run the full build before the update package`);
    }
  }
  const read = (name) => JSON.parse(readFileSync(join(generated, name), "utf8"));
  const prepared = { version: read("server-ce/desktop-bundle.json").desktop_version, ...read("bundle-flavor.json") };
  const expected = { version, flavor: "full", target, hybrid_only: hybridOnly, uos };
  for (const [key, value] of Object.entries(expected)) {
    if (prepared[key] !== value) {
      throw new Error(`generated/ holds ${key}=${prepared[key]} but the update package needs ${key}=${value}; run the full build first`);
    }
  }
  mkdirSync(join(generated, "update"), { recursive: true });
  const placeholder = join(generated, "update", "runtime-core.tar.gz");
  writeFileSync(placeholder, "");
  return placeholder;
}
