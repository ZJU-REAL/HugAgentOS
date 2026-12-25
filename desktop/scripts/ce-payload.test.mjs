import assert from "node:assert/strict";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { spawnSync } from "node:child_process";

import { assertDerivedCeRepository, stageTrackedCeRepository } from "./ce-payload.mjs";
import { tempDir, writeFixtureFile } from "./test-helpers.mjs";

function git(root, args) {
  const result = spawnSync("git", args, { cwd: root, encoding: "utf8", shell: false });
  if (result.status !== 0) throw new Error(result.stderr || `git ${args.join(" ")} failed`);
}

function createCeFixture(t) {
  const root = tempDir(t, "hugagent-ce-payload-");
  writeFileSync(join(root, ".hugagent-edition"), "ce\n");
  writeFileSync(join(root, ".gitignore"), "desktop/generated/\nuntracked.txt\n");
  writeFixtureFile(root, "src/backend/app.py", 'print("tracked")\n');
  writeFileSync(join(root, "untracked.txt"), "do not bundle\n");
  git(root, ["init", "--quiet"]);
  git(root, ["config", "user.name", "Release Test"]);
  git(root, ["config", "user.email", "release-test@example.com"]);
  git(root, ["add", ".hugagent-edition", ".gitignore", "src/backend/app.py"]);
  git(root, ["commit", "--quiet", "-m", "fixture"]);
  return { root, output: join(root, "desktop", "generated", "server-ce") };
}

test("stages only tracked files from an already-derived CE repository", (t) => {
  const { root, output } = createCeFixture(t);
  assert.equal(stageTrackedCeRepository(root, output, { requireClean: true }), 3);
  assert.equal(readFileSync(join(output, ".hugagent-edition"), "utf8"), "ce\n");
  assert.equal(readFileSync(join(output, "src", "backend", "app.py"), "utf8"), 'print("tracked")\n');
  assert.equal(existsSync(join(output, "untracked.txt")), false);
});

test("never stages deployment credentials even when tracked", (t) => {
  const { root, output } = createCeFixture(t);
  writeFileSync(join(root, "cube-node-key"), "fixture-only credential");
  git(root, ["add", "cube-node-key"]);
  git(root, ["commit", "--quiet", "-m", "tracked deployment fixture"]);
  stageTrackedCeRepository(root, output, { requireClean: true });
  assert.equal(existsSync(join(output, "cube-node-key")), false);
  assert.equal(existsSync(join(root, "cube-node-key")), true);
});

for (const [state, change] of [
  ["a tracked file is modified", (root) => writeFileSync(join(root, "src", "backend", "app.py"), 'print("dirty")\n')],
  ["a tracked change is staged", (root) => {
    writeFileSync(join(root, "src", "backend", "app.py"), 'print("staged")\n');
    git(root, ["add", "src/backend/app.py"]);
  }],
  ["a non-ignored untracked file exists", (root) => writeFileSync(join(root, "stray-source.py"), 'print("untracked")\n')],
]) {
  test(`rejects release staging when ${state}`, (t) => {
    const { root, output } = createCeFixture(t);
    change(root);
    assert.throws(() => stageTrackedCeRepository(root, output, { requireClean: true }), /clean Git checkout/);
  });
}

test("rejects fallback staging without the derived CE marker", (t) => {
  const root = tempDir(t, "hugagent-not-ce-");
  assert.throws(() => assertDerivedCeRepository(root), /does not identify this checkout/);
});

test("rejects a payload output outside the repository", (t) => {
  const { root } = createCeFixture(t);
  const output = tempDir(t, "hugagent-ce-output-");
  assert.throws(() => stageTrackedCeRepository(root, output), /inside the repository/);
});
