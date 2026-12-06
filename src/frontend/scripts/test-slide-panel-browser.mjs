// Right-side panel motion: SlidePanel expands by width (default), falls back to the slide
// where the panel covers the conversation, fades under reduced motion, and hands the
// width back to CSS once it has opened.
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { mkdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

const output = resolve('node_modules/.tmp/slide-panel-browser');
await mkdir(output, { recursive: true });
await build({
  stdin: {
    contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { Layout } from 'antd';
import { SlidePanel } from './src/components/common/SlidePanel';
import { usePaneOcclusion } from './src/hooks/usePaneOcclusion';
import './src/styles/index';

function Fixture() {
  const [open, setOpen] = React.useState(false);
  const [full, setFull] = React.useState(false);
  const [tool, setTool] = React.useState(false);
  const [slide, setSlide] = React.useState(false);
  const [width, setWidth] = React.useState(0);
  const { paneRef, hidden } = usePaneOcclusion(open, full);
  window.fixture = { setOpen, setFull, setTool, setSlide, setWidth };
  return (
    <Layout className="jx-appShell" style={{ height: '100vh' }}>
      <Layout.Sider width={260} className="jx-sider">Sidebar</Layout.Sider>
      <Layout className={'jx-appMainLayout' + (full ? ' is-canvasFullscreen' : '')}
        style={{ overflow: 'hidden', '--jx-canvas-preferred-width': width ? width + 'px' : undefined }}>
        <div ref={paneRef} inert={hidden} aria-hidden={hidden || undefined}
          className={'jx-primaryPane is-chatSurface' + (open ? ' is-canvasOpen' : '')}>
          <div className="jx-mainRow">
            <div className="jx-conversationColumn">
              <Layout.Content className="jx-content"><div className="jx-panel" data-panel="chat"><button>Chat</button></div></Layout.Content>
            </div>
            <SlidePanel show={tool && !open} panelKey="tool-result-panel" x={20} duration={0.22} mode={slide ? 'slide' : undefined}>
              <div className="jx-toolResultPanel">Tool result</div>
            </SlidePanel>
          </div>
        </div>
        <SlidePanel show={open} panelKey="canvas" x={30} duration={0.28}
          className={'jx-canvasPanelSlot jx-rightSidebarSlot' + (full ? ' is-fullscreen' : '')}>
          <div className="jx-rightSidebar"><button>Canvas action</button><table><tbody><tr><td>{'cell '.repeat(40)}</td></tr></tbody></table></div>
        </SlidePanel>
      </Layout>
    </Layout>
  );
}
createRoot(document.getElementById('root')).render(<Fixture />);
`,
    resolveDir: process.cwd(),
    loader: 'tsx',
  },
  outfile: resolve(output, 'fixture.js'),
  bundle: true,
  format: 'esm',
  jsx: 'automatic',
  define: { 'import.meta.env': '{}' },
  loader: { '.svg': 'dataurl', '.png': 'dataurl', '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl' },
});

const browser = await chromium.launch({
  headless: true,
  ...(process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {}),
});

async function openPage({ width = 1600, reducedMotion = 'no-preference' } = {}) {
  const page = await browser.newPage({ viewport: { width, height: 900 }, reducedMotion });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.errors = errors;
  await page.route('http://panel.test/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/fixture.js' || path === '/fixture.css') {
      return route.fulfill({
        body: await readFile(resolve(output, path.slice(1))),
        contentType: path.endsWith('.js') ? 'text/javascript' : 'text/css',
      });
    }
    return route.fulfill({
      contentType: 'text/html',
      body: '<html><head><link rel="stylesheet" href="/fixture.css"></head><body style="margin:0"><div id="root"></div><script type="module" src="/fixture.js"></script></body></html>',
    });
  });
  await page.goto('http://panel.test');
  await page.getByRole('button', { name: 'Chat', exact: true }).waitFor();
  await page.evaluate(() => {
    // Count inert flips on the primary pane over the whole run.
    window.inertFlips = 0;
    new MutationObserver(records => { window.inertFlips += records.length; })
      .observe(document.querySelector('.jx-primaryPane'), { attributes: true, attributeFilter: ['inert'] });
  });
  return page;
}

/** Run an action and sample the frame every animation frame until it settles. */
async function sample(page, selector, action, ms = 520) {
  return page.evaluate(async ({ selector, action, ms }) => {
    const frames = [];
    const read = () => {
      const frame = document.querySelector(selector);
      const pane = document.querySelector('.jx-primaryPane');
      if (!frame) { frames.push(null); return; }
      const child = frame.firstElementChild;
      const style = getComputedStyle(frame);
      frames.push({
        width: frame.getBoundingClientRect().width,
        childWidth: child.getBoundingClientRect().width,
        paneWidth: pane.getBoundingClientRect().width,
        opacity: Number(style.opacity),
        transform: style.transform,
        inlineWidth: frame.style.width,
        inlineMinWidth: child.style.minWidth,
        overflow: frame.style.overflow,
        motion: frame.dataset.panelMotion,
        phase: frame.dataset.panelPhase,
      });
    };
    const [fn, ...args] = action;
    window.fixture[fn](...args);
    const start = performance.now();
    await new Promise(done => {
      const tick = () => { read(); performance.now() - start < ms ? requestAnimationFrame(tick) : done(); };
      requestAnimationFrame(tick);
    });
    return frames;
  }, { selector, action, ms });
}

/** The main area inside the frame's gutter. */
const mainWidth = () => { const main = document.querySelector('.jx-appMainLayout'); return main.getBoundingClientRect().width - parseFloat(getComputedStyle(main).paddingRight); };
const CANVAS = '.jx-canvasPanelSlot';
const TOOL = '.jx-mainRow > div:last-child';
const near = (a, b, tolerance = 1.5) => Math.abs(a - b) <= tolerance;

try {
  // ── Desktop: expand is the default ──
  const page = await openPage();
  const layoutWidth = await page.evaluate(mainWidth);
  const natural = Math.min(Math.max(400, layoutWidth * 0.66), layoutWidth - 420);

  let frames = await sample(page, CANVAS, ['setOpen', true]);
  const live = frames.filter(Boolean);
  assert.equal(live[0].motion, 'expand', 'canvas uses expand by default');
  const mid = live.filter(frame => frame.width > 20 && frame.width < natural - 20);
  assert.ok(mid.length >= 3, 'width grows over several frames: ' + JSON.stringify(live.map(f => Math.round(f.width))));
  for (const frame of mid) {
    assert.ok(near(frame.childWidth, natural), 'content stays pinned to the target width while the frame clips it');
    assert.equal(frame.overflow, 'hidden');
    assert.ok(near(frame.paneWidth + frame.width, layoutWidth), 'the conversation shrinks beside the panel');
    assert.equal(frame.opacity, 1);
  }
  for (let i = 1; i < live.length; i += 1) assert.ok(live[i].width >= live[i - 1].width - 0.5, 'enter width never shrinks');
  let end = live.at(-1);
  assert.equal(end.phase, 'open');
  assert.ok(near(end.width, natural), `opens at the CSS slot width (${end.width} vs ${natural})`);
  assert.equal(end.inlineWidth, '', 'inline width is removed after the enter animation');
  assert.equal(end.inlineMinWidth, '', 'content pin is removed after the enter animation');
  assert.equal(end.overflow, '');

  // Drag-to-resize writes --jx-canvas-preferred-width; CSS takes over immediately.
  await page.evaluate(() => window.fixture.setWidth(520));
  await page.waitForFunction(() => Math.abs(document.querySelector('.jx-canvasPanelSlot').getBoundingClientRect().width - 520) < 1.5);

  assert.equal(await page.evaluate(() => window.inertFlips), 0, 'expanding the split never toggles inert on the primary pane');
  // Fullscreen toggles stay instant: no width animation, no phase change.
  frames = await sample(page, CANVAS, ['setFull', true], 200);
  assert.ok(frames.every(frame => frame.phase === 'open' && frame.inlineWidth === ''), 'fullscreen does not animate');
  assert.ok(near(frames[0].width, layoutWidth), 'fullscreen covers the main area on the first frame');
  frames = await sample(page, CANVAS, ['setFull', false], 200);
  assert.ok(near(frames[0].width, 520), 'leaving fullscreen restores the docked width on the first frame');

  // Exit collapses the width while the content stays rendered at its last width.
  frames = await sample(page, CANVAS, ['setOpen', false]);
  const exiting = frames.filter(Boolean);
  assert.equal(exiting[0].phase, 'exiting');
  const shrinking = exiting.filter(frame => frame.width > 20 && frame.width < 500);
  assert.ok(shrinking.length >= 2, 'width collapses over several frames');
  assert.ok(shrinking.every(frame => near(frame.childWidth, 520)), 'content keeps its width during exit (no reflow, no collapsed panes)');
  assert.equal(frames.at(-1), null, 'panel unmounts after the exit');
  assert.ok(await page.evaluate(() => !!document.querySelector('.jx-primaryPane') && document.querySelector('.jx-primaryPane').getBoundingClientRect().width) >= layoutWidth - 1);

  // A user-resized width is the next expand target.
  frames = await sample(page, CANVAS, ['setOpen', true]);
  assert.ok(frames.filter(Boolean).filter(frame => frame.width > 20 && frame.width < 500).every(frame => near(frame.childWidth, 520)));
  assert.ok(near(frames.at(-1).width, 520));

  // Interrupting the enter reverses from the visible width without jumping.
  await page.evaluate(() => window.fixture.setOpen(false));
  await page.waitForFunction(() => !document.querySelector('.jx-canvasPanelSlot'));
  frames = await page.evaluate(async () => {
    window.fixture.setOpen(true);
    await new Promise(done => setTimeout(done, 120));
    const before = document.querySelector('.jx-canvasPanelSlot').getBoundingClientRect().width;
    window.fixture.setOpen(false);
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
    const after = document.querySelector('.jx-canvasPanelSlot').getBoundingClientRect().width;
    return { before, after };
  });
  assert.ok(frames.before > 50 && frames.after <= frames.before + 1 && frames.after > frames.before - 120, JSON.stringify(frames));
  await page.waitForFunction(() => !document.querySelector('.jx-canvasPanelSlot'));

  // Closing from fullscreen fades in place (slot is out of flow) instead of collapsing.
  await page.evaluate(() => window.fixture.setOpen(true));
  await page.waitForFunction(() => document.querySelector('.jx-canvasPanelSlot')?.dataset.panelPhase === 'open');
  await page.evaluate(() => window.fixture.setFull(true));
  frames = await sample(page, CANVAS, ['setOpen', false], 400);
  const fading = frames.filter(Boolean);
  assert.equal(fading[0].motion, 'slide');
  assert.ok(fading.every(frame => near(frame.width, layoutWidth)), 'fullscreen exit keeps the full width');
  assert.ok(fading.some(frame => frame.opacity < 0.9), 'fullscreen exit fades');
  await page.evaluate(() => window.fixture.setFull(false));
  await page.waitForFunction(() => !document.querySelector('.jx-primaryPane').hasAttribute('inert'));
  await page.evaluate(() => { window.inertFlips = 0; });

  // Tool-result panel: expands to its own natural width (360px).
  frames = await sample(page, TOOL, ['setTool', true]);
  const tool = frames.filter(Boolean);
  assert.equal(tool[0].motion, 'expand');
  assert.ok(tool.some(frame => frame.width > 20 && frame.width < 340), 'tool panel grows');
  assert.ok(tool.filter(frame => frame.width > 20 && frame.width < 340).every(frame => near(frame.childWidth, 360)));
  assert.ok(near(tool.at(-1).width, 360));
  assert.equal(tool.at(-1).inlineWidth, '');

  // Opening the canvas swaps the panels in one motion: the tool panel collapses while the
  // canvas expands, so the conversation never jumps to full width in between.
  const swap = await page.evaluate(async () => {
    window.fixture.setOpen(true);
    const widths = [];
    const start = performance.now();
    await new Promise(done => {
      const tick = () => {
        widths.push(document.querySelector('.jx-conversationColumn').getBoundingClientRect().width);
        performance.now() - start < 500 ? requestAnimationFrame(tick) : done();
      };
      requestAnimationFrame(tick);
    });
    return widths;
  });
  const maxColumn = Math.max(...swap);
  assert.ok(maxColumn < layoutWidth - 360 + 120, 'swap does not flash the conversation to full width: ' + maxColumn);
  await page.evaluate(() => { window.fixture.setOpen(false); window.fixture.setTool(false); });
  await page.waitForFunction(() => !document.querySelector('.jx-canvasPanelSlot'));

  // mode="slide" keeps the legacy fade + x offset.
  await page.evaluate(() => window.fixture.setSlide(true));
  frames = await sample(page, TOOL, ['setTool', true], 300);
  const slide = frames.filter(Boolean);
  assert.equal(slide[0].motion, undefined, 'slide mode does not use the expand frame');
  assert.ok(near(slide[0].width, 360), 'slide mode has full width from the first frame');
  assert.ok(slide.some(frame => frame.transform !== 'none' && frame.transform !== 'matrix(1, 0, 0, 1, 0, 0)'), 'slide mode moves along x');

  assert.equal(await page.evaluate(() => window.inertFlips), 0, 'panel swaps and slide mode never toggle inert on the primary pane');
  assert.deepEqual(page.errors, []);
  await page.close();

  // ── Narrow workspace: the canvas covers the pane, so it slides ──
  const narrow = await openPage({ width: 1000 });
  frames = await sample(narrow, CANVAS, ['setOpen', true], 400);
  const cover = frames.filter(Boolean);
  const coverWidth = await narrow.evaluate(mainWidth);
  assert.equal(cover[0].motion, 'slide');
  assert.ok(cover.every(frame => near(frame.width, coverWidth)), 'overlay canvas is full width from the first frame');
  assert.ok(cover[0].opacity < 1);
  assert.equal(await narrow.evaluate(() => document.querySelector('.jx-primaryPane').hasAttribute('inert')), true);
  frames = await sample(narrow, CANVAS, ['setOpen', false], 400);
  assert.equal(frames.at(-1), null);
  assert.equal(await narrow.evaluate(() => window.inertFlips), 2, 'inert flips exactly once on open and once on close');
  assert.deepEqual(narrow.errors, []);
  await narrow.close();

  // ── Phone width: mobile shell also covers the pane ──
  const phone = await openPage({ width: 390 });
  frames = await sample(phone, CANVAS, ['setOpen', true], 400);
  assert.equal(frames.filter(Boolean)[0].motion, 'slide');
  assert.deepEqual(phone.errors, []);
  await phone.close();

  // ── Reduced motion: opacity only ──
  const still = await openPage({ reducedMotion: 'reduce' });
  frames = await sample(still, CANVAS, ['setOpen', true], 300);
  const faded = frames.filter(Boolean);
  assert.equal(faded[0].motion, 'fade');
  const stillWidth = faded.at(-1).width;
  assert.ok(faded.every(frame => near(frame.width, stillWidth) && frame.inlineWidth === ''), 'reduced motion never animates width');
  assert.ok(faded.every(frame => frame.transform === 'none' || frame.transform === 'matrix(1, 0, 0, 1, 0, 0)'), 'reduced motion never moves');
  assert.ok(faded[0].opacity < 1 && faded.at(-1).opacity === 1);
  frames = await sample(still, CANVAS, ['setOpen', false], 300);
  assert.ok(frames.filter(Boolean).every(frame => near(frame.width, stillWidth)));
  assert.equal(frames.at(-1), null);
  assert.deepEqual(still.errors, []);
  await still.close();

  console.log('PASS slide panel: expand default with pinned content and CSS width hand-off, resize target, fullscreen no-op and in-place exit, interrupt, tool panel, swap, slide mode, overlay/phone slide, reduced-motion fade, stable inert');
} finally {
  await browser.close();
}
