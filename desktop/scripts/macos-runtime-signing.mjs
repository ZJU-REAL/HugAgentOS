// Code signing of the offline runtime on macOS: every Mach-O file, innermost first, then the
// bundles that seal them. Signing replaces all upstream signatures, so local symbols are
// stripped in the same pass (about 220 MB unpacked).
import { closeSync, openSync, readdirSync, readSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";

import { assertMacosSigning } from "./macos-signing.mjs";
import { run } from "./process-utils.mjs";

const OFFICECLI = "python/bin/officecli";
const LIBREOFFICE_APP = "native/libreoffice/LibreOffice.app";
/** Paths per codesign/strip call; well below the macOS argument-length limit. */
const BATCH = 200;

const entitlements = (name) => fileURLToPath(new URL(`./${name}.entitlements.plist`, import.meta.url));

/** The hardened-runtime exceptions a file or bundle needs, or null. */
export function runtimeEntitlements(name, mode) {
  // OfficeCLI embeds CoreCLR, which needs JIT permission.
  if (name === OFFICECLI) return entitlements("officecli-jit");
  // Playwright's driver is a Node executable (V8).
  if (name.endsWith("/site-packages/playwright/driver/node")) return entitlements("node-jit");
  // Self-signed Python has no Team ID, so native wheels need an exception.
  if (name === "python/bin/python3.11" && mode === "self-signed") return entitlements("python-self-signed");
  // LibreOffice generates UNO vtables at run time. Self-signed builds also have no Team ID, so
  // its executable must load its bundled libraries. Sealing the .app re-signs that executable.
  if (name === LIBREOFFICE_APP || name === `${LIBREOFFICE_APP}/Contents/MacOS/soffice`) {
    return mode === "self-signed" ? entitlements("libreoffice-self-signed") : entitlements("libreoffice-jit");
  }
  return null;
}

/** "object" (relocatable .o), "image" (executable, library, bundle) or null when not Mach-O. */
export function machOKind(path) {
  const header = Buffer.alloc(16);
  const descriptor = openSync(path, "r");
  try {
    if (readSync(descriptor, header, 0, 16, 0) < 16) return null;
  } finally {
    closeSync(descriptor);
  }
  if (header.readUInt32LE(0) === 0xfeedfacf) return header.readUInt32LE(12) === 1 ? "object" : "image";
  // Universal binary. Java class files share the magic; there this field is a version >= 45.
  if (header.readUInt32BE(0) === 0xcafebabe && header.readUInt32BE(4) < 45) return "image";
  return null;
}

/** Mach-O files and nested bundles below root, each in the order they must be signed. */
export function macRuntimeSigningTargets(root) {
  const files = [], bundles = [];
  const visit = (directory) => {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const path = join(directory, entry.name);
      if (entry.isDirectory()) {
        visit(path);
        if (/\.(app|framework|appex|xpc|mdimporter|qlgenerator)$/.test(path)) bundles.push(path);
      } else if (entry.isFile()) {
        const kind = machOKind(path);
        if (kind) files.push({ path, kind });
      }
    }
  };
  visit(root);
  // Signing a framework executable also seals its bundle. Sign its helpers first.
  const depth = ({ path }) => path.split(sep).length;
  files.sort((a, b) => depth(b) - depth(a) || a.path.localeCompare(b.path));
  return { files, bundles };
}

/** Consecutive paths with the same entitlements, at most `BATCH` each, in signing order. */
export function signingBatches(root, paths, mode) {
  const batches = [];
  for (const path of paths) {
    const needed = mode === "ad-hoc" ? null : runtimeEntitlements(relative(root, path).split(sep).join("/"), mode);
    const last = batches.at(-1);
    if (last && last.entitlements === needed && last.paths.length < BATCH) last.paths.push(path);
    else batches.push({ entitlements: needed, paths: [path] });
  }
  return batches;
}

export function signMacRuntime(root) {
  const { identity, mode } = assertMacosSigning();
  if (mode === "ad-hoc") {
    console.warn("[desktop] Explicit local-test ad-hoc signing; this runtime must not be released.");
  }
  const { files, bundles } = macRuntimeSigningTargets(root);
  // -x keeps every exported symbol. OfficeCLI's managed code is appended to its executable,
  // which strip would drop.
  const strippable = files.filter(({ path, kind }) => kind === "image" && path !== join(root, OFFICECLI));
  for (let start = 0; start < strippable.length; start += BATCH) {
    run("/usr/bin/strip", ["-x", "-no_code_signature_warning", ...strippable.slice(start, start + BATCH).map(({ path }) => path)]);
  }
  const options = mode === "ad-hoc" ? []
    : [mode === "self-signed" ? "--timestamp=none" : "--timestamp", "--options", "runtime"];
  // Bundles last: re-sealing covers the Mach-O files signed above.
  for (const batch of signingBatches(root, [...files.map(({ path }) => path), ...bundles], mode)) {
    run("/usr/bin/codesign", ["--force", "--sign", identity, ...options,
      ...(batch.entitlements ? ["--entitlements", batch.entitlements] : []), ...batch.paths]);
  }
  for (const path of bundles.filter((path) => path.endsWith(".app"))) {
    run("/usr/bin/codesign", ["--verify", "--deep", "--strict", path]);
  }
}
