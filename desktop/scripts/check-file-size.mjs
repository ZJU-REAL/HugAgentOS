// Main-process and preload modules stay under 400 lines (src/MODULES.md).
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const MAX_LINES = 400;

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
for (const entry of readdirSync(join(root, "src"), { withFileTypes: true, recursive: true })) {
  if (entry.isDirectory() || !/\.(ts|mts|cts)$/.test(entry.name)) continue;
  const path = join(entry.parentPath, entry.name);
  const lines = readFileSync(path, "utf8").split("\n").length - 1;
  if (lines <= MAX_LINES) continue;
  console.error(`${relative(root, path)}: ${lines} lines (limit ${MAX_LINES}); split the module.`);
  process.exitCode = 1;
}
