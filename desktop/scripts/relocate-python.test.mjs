import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { relocatePython } from "./relocate-python.mjs";

function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), "relocate python-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const write = (name, text, mode = 0o644) => {
    mkdirSync(join(root, name, ".."), { recursive: true });
    writeFileSync(join(root, name), text);
    chmodSync(join(root, name), mode);
  };
  return { root, write };
}

test("console scripts start the Python beside them after the runtime moves", { skip: process.platform === "win32" }, (t) => {
  const { root, write } = fixture(t);
  const build = join(root, "build");
  // Stands in for Python: reports that it was started, and with which arguments.
  write("build/bin/python3.11", '#!/bin/sh\necho "$(dirname -- "$0")|$2"\n', 0o755);
  write("build/bin/long", `#!/bin/sh\n'''exec' '${build}/bin/python3.11' "$0" "$@"\n' '''\nimport sys\n`, 0o755);
  write("build/bin/short", `#!${build}/bin/python3.11\nimport sys\n`, 0o755);
  write("build/bin/tool", "\x7fELF", 0o755);
  write("build/lib/python3.11/_sysconfigdata__linux_.py", `vars = {'prefix': '/managed/cpython', 'bin': '${build}/bin'}\n`);
  relocatePython(build, ["/managed/cpython", build], "linux");

  const moved = join(root, "some where");
  renameSync(build, moved);
  for (const name of ["long", "short"]) {
    const result = spawnSync(join(moved, "bin", name), ["argument"], { encoding: "utf8" });
    assert.equal(result.stdout.trim(), `${join(moved, "bin")}|argument`, result.stderr);
    assert.match(readFileSync(join(moved, "bin", name), "utf8"), /\nimport sys\n$/);
  }
  assert.equal(readFileSync(join(moved, "lib/python3.11/_sysconfigdata__linux_.py"), "utf8"),
    "vars = {'prefix': '/install', 'bin': '/install/bin'}\n");
});

test("Windows launchers that embed a build path are dropped, real programs stay", (t) => {
  const { root, write } = fixture(t);
  write("python/Scripts/pip.exe", "MZ launcher D:\\build\\python\\python.exe");
  write("python/Scripts/uv.exe", "MZ program");
  relocatePython(join(root, "python"), ["D:\\build\\python"], "win32");
  assert.equal(existsSync(join(root, "python/Scripts/pip.exe")), false);
  assert.ok(existsSync(join(root, "python/Scripts/uv.exe")));
});
