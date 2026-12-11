import assert from "node:assert/strict";
import test from "node:test";

import { latestJson } from "./release-latest-json.mjs";

test("latest.json lists each full updater artifact under its platform key", () => {
  const manifest = latestJson({
    "HugAgentOS_1.0.6_x64-setup.exe.sig": "win\n",
    "HugAgentOS_1.0.6_x64-update-setup.exe.sig": "slim",
    "HugAgentOS_1.0.6_aarch64.app.tar.gz.sig": "arm",
    "HugAgentOS_1.0.6_x64.app.tar.gz.sig": "intel",
    "HugAgentOS_1.0.6_amd64.AppImage.sig": "linux",
  }, { version: "1.0.6", base: "https://example.invalid/dl/", pubDate: "2026-01-01T00:00:00.000Z" });
  assert.equal(manifest.pub_date, "2026-01-01T00:00:00Z");
  assert.deepEqual(Object.keys(manifest.platforms).sort(), ["darwin-aarch64", "darwin-x86_64", "linux-x86_64", "windows-x86_64"]);
  assert.deepEqual(manifest.platforms["windows-x86_64"], {
    signature: "win", url: "https://example.invalid/dl/HugAgentOS_1.0.6_x64-setup.exe",
  });
  assert.throws(() => latestJson({}, { version: "1", base: "x" }), /No updater signatures/);
});
