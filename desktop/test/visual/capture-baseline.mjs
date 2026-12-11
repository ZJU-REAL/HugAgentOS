#!/usr/bin/env node
// Shoots the shell-page scenes (scenes.mjs) in Chromium (the desktop shell's engine) via Playwright.
//
//   node desktop/test/visual/capture-baseline.mjs --platform macos --out <dir>
//   node desktop/test/visual/capture-baseline.mjs --platform windows --scale 1 --out <dir>
//   --only <scene,…>   subset;  --appearance light|dark   one appearance;  --channel msedge   Edge build
//
// The page HTML comes from shell-pages.mjs (the shell's own page code), served by scene-server.mjs with
// stubbed shell state. Compare the result with baseline/<os>/ using compare.mjs.
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { APPEARANCES, MANUAL, SCENES } from './scenes.mjs';
import { startSceneServer } from './scene-server.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const arg = (name, fallback) => { const i = process.argv.indexOf(`--${name}`); return i > 0 ? process.argv[i + 1] : fallback; };
const engine = 'chromium';
const platform = arg('platform', process.platform === 'darwin' ? 'macos' : process.platform === 'win32' ? 'windows' : 'linux');
const outDir = arg('out', join(here, 'baseline', platform === 'macos' ? 'darwin' : platform === 'windows' ? 'win32' : 'linux'));
const only = arg('only', '')?.split(',').filter(Boolean) ?? [];
const appearances = arg('appearance') ? [arg('appearance')] : APPEARANCES;
// Animations and transitions are frozen so shots are deterministic; the same CSS is used for every engine.
export const FREEZE_CSS = '*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important}';

const scenes = SCENES.filter((s) => only.length === 0 || only.includes(s.name));
mkdirSync(outDir, { recursive: true });
const server = await startSceneServer({ platform });
const jobs = [];
for (const scene of scenes) {
  for (const appearance of appearances) {
    jobs.push({
      scene: scene.name, url: server.urlFor(scene), width: scene.size.width, height: scene.size.height,
      out: join(outDir, `${scene.name}.${appearance}.png`), appearance, settleMs: 1200, script: scene.script ?? null, css: FREEZE_CSS,
    });
  }
}

try {
  await captureChromium(jobs, arg('channel'));
} finally {
  await server.close();
}

const manifest = {
  engine, platform, captured: new Date().toISOString().slice(0, 10),
  source: 'shell pages rendered by test/visual/shell-pages.mjs (src/main/proxy) from desktop/shared',
  scale: 'device pixels (backing scale of the capturing machine)',
  shots: jobs.map((j) => ({ file: j.out.split(/[\\/]/).pop(), scene: j.scene, appearance: j.appearance, window: `${j.width}x${j.height}` })),
  manual: MANUAL,
};
writeFileSync(join(outDir, 'manifest.json'), `${JSON.stringify(manifest, null, 2)}\n`);
console.log(`${jobs.length} shots → ${outDir}`);

async function captureChromium(list, channel) {
  // Playwright is not a desktop dependency; use whichever installation is resolvable (e.g. src/frontend's).
  const pwPath = process.env.PW_MODULE ?? 'playwright';
  const { chromium } = await import(pwPath);
  const browser = await chromium.launch({ headless: true, ...(channel ? { channel } : {}), ...(process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {}) });
  try {
    for (const job of list) {
      const context = await browser.newContext({ viewport: { width: job.width, height: job.height }, deviceScaleFactor: Number(arg('scale', '2')), colorScheme: job.appearance });
      const page = await context.newPage();
      await page.goto(job.url);
      await page.addStyleTag({ content: job.css });
      await page.waitForTimeout(job.settleMs);
      if (job.script) await page.evaluate(job.script);
      await page.waitForTimeout(400);
      await page.screenshot({ path: job.out });
      console.log(`wrote ${job.out}`);
      await context.close();
    }
  } finally {
    await browser.close();
  }
}
