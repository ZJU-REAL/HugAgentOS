// Window creation parameters against windows.baseline.json (the 1.0.5 desktop shell).
//
// Reads the data the shell exports:
//   src/main/windows/specs.ts   export const windowSpecs: Record<label, WindowSpec | ((platform) => WindowSpec)>
//     WindowSpec uses the baseline's key names (title, width, height, minWidth, minHeight, resizable,
//     minimizable, maximizable, closable, alwaysOnTop, skipTaskbar, center, show, focused, decorations,
//     titleBarStyle, hiddenTitle, trafficLightPosition, globalShortcut). `title` may use '{brand}' or be a
//     function (brand) => string; per-platform values may be given as { macos, windows, linux }.
//   src/main/windows/sizing.ts  export function adaptiveWindowDimensions(physicalWidth, physicalHeight, scale)
//     → { width, height, minWidth, minHeight } (or a [w, h, minW, minH] tuple), the 1.0.5 sizing algorithm.
// The Electron integration tests (test/electron) check the BrowserWindows actually created against the same
// baseline; this file checks the declared specs and runs without Electron.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as brandModule from '../../src/main/config/brand.ts';
import { adaptiveWindowDimensions as shellWindowDimensions } from '../../src/main/windows/sizing.ts';
import { windowSpecs } from '../../src/main/windows/specs.ts';
import { adaptiveWindowDimensions, type Dimensions, type WindowSizing } from './baseline-tools.ts';
import { baseline, PLATFORMS, type PlatformName } from './helpers.ts';

type Spec = Record<string, unknown>;
interface WindowsBaseline {
  app: Record<string, unknown>;
  mainWindowSizing: WindowSizing;
  windows: Record<string, Spec>;
}
const recorded = baseline<WindowsBaseline>('windows.baseline.json');
const BRAND = 'HugAgentOS';
// Keys that describe how the 1.0.5 shell wired the window rather than an option to compare one-to-one.
const NOT_OPTIONS = new Set(['label', 'labels', 'source', 'url', 'sizing', 'page', 'showWhen', 'downloadHandler', 'dragDropHandler']);

function forPlatform(value: unknown, platform: PlatformName): unknown {
  if (value && typeof value === 'object' && !Array.isArray(value) && PLATFORMS.some((p) => p in value)) {
    return (value as Record<string, unknown>)[platform];
  }
  return value;
}

function resolveSpec(raw: unknown, platform: PlatformName): Spec {
  const spec = (typeof raw === 'function' ? (raw as (p: PlatformName) => unknown)(platform) : raw) as Spec;
  const out: Spec = {};
  for (const [key, value] of Object.entries(spec ?? {})) {
    let v = forPlatform(value, platform);
    if (key === 'title' && typeof v === 'function') v = (v as (brand: string) => string)(BRAND);
    out[key] = v;
  }
  return out;
}

function toDimensions(value: unknown): Dimensions {
  if (Array.isArray(value)) {
    const [width, height, minWidth, minHeight] = value as number[];
    return { width: width!, height: height!, minWidth: minWidth!, minHeight: minHeight! };
  }
  return value as Dimensions;
}

test('baseline sizing reproduces the 1.0.5 sizing cases', () => {
  const s = recorded.mainWindowSizing;
  assert.deepEqual(adaptiveWindowDimensions(s, 1920, 1080, 2), { width: 928, height: 520, minWidth: 928, minHeight: 520 });
  assert.deepEqual(adaptiveWindowDimensions(s, 3840, 2160, 2), { width: 1680, height: 972, minWidth: 960, minHeight: 640 });
  const air = adaptiveWindowDimensions(s, 2880, 1864, 2);
  assert.ok(Math.abs(air.width - 1324.8) < 0.01 && Math.abs(air.height - 838.8) < 0.01, JSON.stringify(air));
  assert.equal(s.zoomSteps.length, 13);
});

test('main window sizing matches the baseline', () => {
  const monitors: [number, number, number][] = [
    [1920, 1080, 1], [1920, 1080, 1.25], [1920, 1080, 1.5], [1920, 1080, 2], [2560, 1440, 1], [2880, 1864, 2],
    [3024, 1964, 2], [3840, 2160, 1.5], [3840, 2160, 2], [1366, 768, 1], [1280, 720, 1], [1024, 768, 1],
    [5120, 2880, 2], [1600, 900, 0.5], [1920, 1080, Number.NaN],
  ];
  for (const [w, h, scale] of monitors) {
    const actual = toDimensions(shellWindowDimensions(w, h, scale));
    const expected = adaptiveWindowDimensions(recorded.mainWindowSizing, w, h, scale);
    for (const key of ['width', 'height', 'minWidth', 'minHeight'] as const) {
      assert.ok(Math.abs(actual[key] - expected[key]) < 1e-6, `${w}x${h}@${scale} ${key}: ${actual[key]} ≠ ${expected[key]}`);
    }
  }
});

test('every baseline window is declared with the same parameters', async (t) => {
  const specs: Record<string, unknown> = windowSpecs;
  for (const [label, expected] of Object.entries(recorded.windows)) {
    await t.test(label, () => {
      assert.ok(label in specs, `windowSpecs has no '${label}' window`);
      for (const platform of PLATFORMS) {
        const actual = resolveSpec(specs[label], platform);
        for (const [key, value] of Object.entries(expected)) {
          if (NOT_OPTIONS.has(key)) continue;
          const want = forPlatform(value, platform);
          if (want === undefined || want === 'adaptive') continue; // platform-specific key absent here / sizing.ts
          const wantText = key === 'title' && typeof want === 'string' ? want.replace('{brand}', BRAND) : want;
          const got = key === 'title' && typeof actual[key] === 'string' ? (actual[key] as string).replace('{brand}', BRAND) : actual[key];
          assert.deepEqual(got, wantText, `${label}.${key} on ${platform}`);
        }
      }
    });
  }
});

test('app identity is unchanged', () => {
  const values = JSON.stringify(brandModule);
  assert.ok(values.includes(String(recorded.app.identifier)), `brand.ts does not carry ${String(recorded.app.identifier)}`);
  assert.ok(values.includes(String(recorded.app.productName)), `brand.ts does not carry ${String(recorded.app.productName)}`);
});
