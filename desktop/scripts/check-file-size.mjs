// Main-process and preload modules stay under 400 lines (src/MODULES.md).
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

export const MAX_LINES = 400;

export function oversizedModules(root) {
  const found = [];
  const walk = (dir) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) walk(path);
      else if (/\.(ts|mts|cts)$/.test(entry.name)) {
        const lines = readFileSync(path, "utf8").split("\n").length - 1;
        if (lines > MAX_LINES) found.push({ path: relative(root, path), lines });
      }
    }
  };
  walk(join(root, "src"));
  return found;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const root = join(dirname(fileURLToPath(import.meta.url)), "..");
  const found = oversizedModules(root);
  for (const { path, lines } of found) console.error(`${path}: ${lines} lines (limit ${MAX_LINES}); split the module.`);
  process.exitCode = found.length ? 1 : 0;
}
