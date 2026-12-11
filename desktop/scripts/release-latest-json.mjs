// Builds the static latest.json attached to GitHub releases from the full (non `-update`) updater
// artifacts' minisign signatures.
//   node scripts/release-latest-json.mjs --dir <downloaded *.sig> --version X.Y.Z --base <download URL prefix>
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import { isSlimArtifact } from "./update-bundle.mjs";

const PLATFORMS = [
  [/_x64-setup\.exe\.sig$/, "windows-x86_64"],
  [/_aarch64\.app\.tar\.gz\.sig$/, "darwin-aarch64"],
  [/_x64\.app\.tar\.gz\.sig$/, "darwin-x86_64"],
  [/_amd64\.AppImage\.sig$/, "linux-x86_64"],
];

export function latestJson(signatures, { version, base, notes = "", pubDate = new Date().toISOString() }) {
  const platforms = {};
  for (const [name, signature] of Object.entries(signatures)) {
    if (isSlimArtifact(name)) continue;
    const match = PLATFORMS.find(([pattern]) => pattern.test(name));
    if (!match) continue;
    const artifact = name.slice(0, -".sig".length);
    platforms[match[1]] = { signature: signature.trim(), url: `${base.replace(/\/+$/, "")}/${encodeURIComponent(artifact)}` };
  }
  if (!Object.keys(platforms).length) throw new Error("No updater signatures found");
  return { version, notes, pub_date: pubDate.replace(/\.\d{3}Z$/, "Z"), platforms };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const { values } = parseArgs({ options: { dir: { type: "string" }, version: { type: "string" }, base: { type: "string" } } });
  if (!values.dir || !values.version || !values.base) throw new Error("--dir, --version and --base are required");
  const signatures = Object.fromEntries(readdirSync(values.dir).filter((name) => name.endsWith(".sig"))
    .map((name) => [name, readFileSync(join(values.dir, name), "utf8")]));
  console.log(JSON.stringify(latestJson(signatures, { version: values.version, base: values.base }), null, 2));
}
