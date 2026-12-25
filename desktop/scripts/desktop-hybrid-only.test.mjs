import assert from "node:assert/strict";
import test from "node:test";

import { resolveHybridOnly } from "./desktop-hybrid-only.mjs";

test("命令行开关或环境变量开启仅混合模式，默认构建不进", () => {
  const env = { JX_DEFAULT_SERVER_BASE: "https://agent.example.test" };
  assert.equal(resolveHybridOnly([], { JX_DESKTOP_HYBRID_ONLY: "0" }), false);
  assert.equal(resolveHybridOnly(["--hybrid-only"], env), true);
  assert.equal(resolveHybridOnly([], { ...env, JX_DESKTOP_HYBRID_ONLY: "1" }), true);
});

test("仅混合模式缺云端地址时硬失败，不打出指向开发默认地址的包", () => {
  for (const base of [undefined, "  ", "agent.example.test"]) {
    assert.throws(() => resolveHybridOnly(["--hybrid-only"], { JX_DEFAULT_SERVER_BASE: base }), /JX_DEFAULT_SERVER_BASE|http\(s\) 地址/);
  }
});
