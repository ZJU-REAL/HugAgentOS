// Installers write the build machine's absolute paths into Python environments. The runtime is
// unpacked somewhere else on every user's machine, so those paths must not survive packaging.
import { readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// uv writes the interpreter's path either directly or, when it is long, through /bin/sh.
const SHEBANG = /^#!(?:\/bin\/sh\n'''exec' (?:'[^'\n]*'|[^ \n]*) "\$0" "\$@"\n' '''|[^\n]*)\n/;

/**
 * Make console scripts (pip, markitdown, ...) start the Python next to them and drop the build
 * paths from sysconfig. `buildPaths` are the directories Python was installed and used from.
 */
export function relocatePython(pythonRoot, buildPaths, platform = process.platform) {
  const mentionsBuild = (bytes) => buildPaths.some((path) => bytes.includes(path));
  if (platform === "win32") {
    // uv's .exe launchers embed the path and cannot be edited. Scripts/ is not on the PATH of
    // local commands; `python -m pip` is the entry point there.
    const scripts = join(pythonRoot, "Scripts");
    for (const name of readdirSync(scripts).filter((name) => name.endsWith(".exe"))) {
      if (mentionsBuild(readFileSync(join(scripts, name)))) rmSync(join(scripts, name));
    }
    return;
  }
  const bin = join(pythonRoot, "bin");
  for (const entry of readdirSync(bin, { withFileTypes: true })) {
    const path = join(bin, entry.name);
    if (!entry.isFile() || readFileSync(path).subarray(0, 2).toString() !== "#!") continue;
    const text = readFileSync(path, "utf8");
    if (!mentionsBuild(text)) continue;
    const relocated = text.replace(SHEBANG, `#!/bin/sh\n'''exec' "$(dirname -- "$0")/python3.11" "$0" "$@"\n' '''\n`);
    if (mentionsBuild(relocated)) throw new Error(`Console script still refers to the build machine: ${path}`);
    writeFileSync(path, relocated);
  }
  // `/install` is the prefix python-build-standalone ships; Python derives the real one itself.
  const library = join(pythonRoot, "lib", "python3.11");
  for (const name of readdirSync(library).filter((name) => /^_sysconfigdata.*\.py$/.test(name))) {
    const path = join(library, name);
    const text = buildPaths.reduce((value, build) => value.replaceAll(build, "/install"), readFileSync(path, "utf8"));
    writeFileSync(path, text);
  }
}
