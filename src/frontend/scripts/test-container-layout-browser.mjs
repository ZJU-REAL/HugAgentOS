import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { buildFixture, openFixturePage, withBrowser } from './lib/browser-harness.mjs';

const { output } = await buildFixture({
  name: 'container-layout-browser', splitting: true,
  contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { ComposerToolbar } from './src/components/chat/ComposerToolbar';
import { ComposerContext } from './src/components/chat/ComposerContext';
import { useModelCapabilitiesStore } from './src/stores/modelCapabilitiesStore';
import './src/styles/variables.css'; import './src/styles/antd.css'; import './src/styles/ui.css'; import './src/styles/common.css'; import './src/styles/chat.css'; import './src/styles/catalog.css'; import './src/styles/projects.css'; import './src/styles/mobile.css';
const noop = () => {};
useModelCapabilitiesStore.setState(s => ({ capabilities: { ...s.capabilities, user_model_switch_enabled: true, user_selectable_models: [{ provider_id: 'long', display_name: 'ExtremelyLongModelNameWithoutAnyBreaks'.repeat(4), is_default: true }] } }));
function Fixture() {
  const [plan, setPlan] = React.useState(true), [workflow, setWorkflow] = React.useState(true), [loop, setLoop] = React.useState(true);
  const [stopping, setStopping] = React.useState(false), [attachOpen, setAttachOpen] = React.useState(false), [projectOpen, setProjectOpen] = React.useState(false);
  const fileRef = React.useRef(null), imageRef = React.useRef(null);
  const state = { isCE: false, isAppAllowed: () => true, isModeOn: () => true, onEnterMode: noop, planMode: plan, workflowModeOn: workflow, loopMode: loop, setLoopMode: setLoop, showLoopEntry: true, onCloseMode: m => m === 'plan' ? setPlan(false) : setWorkflow(false), canReadImage: true, imageInputRef: imageRef, agents: [], skills: [], connectors: [], installedPlugins: [], activeLocalMode: false, setMySpaceImportOpen: noop, mySpaceImportOpen: false, attachOpen, setAttachOpen, fetchAgents: noop, bindChatProject: noop, unbindChatProject: noop, projects: [], boundProjectId: 'long', boundProjectName: 'LongProjectNameWithoutAnyBreaks'.repeat(10), currentChatId: 'test', draftKey: 'test', onPickProject: noop, isDesktopShell: false, setProjectCreateModalOpen: noop, setProjectOpen, fetchProjects: noop, projectOpen, setInput: noop, uploadingFiles: new Set() };
  return <><section id="toolbar-host" className="jx-composer"><ComposerContext state={state} /><ComposerToolbar state={state} editor={{ forkPending: false, sendFromComposer: () => { document.documentElement.dataset.sent = 'yes'; setStopping(true); }, onPickAgentFromMenu: noop, onPickSkillFromMenu: noop, onPickConnectorFromMenu: noop, onPickPluginFromMenu: noop }} options={{ abort: () => { document.documentElement.dataset.stopped = 'yes'; setStopping(false); } }} fileInputRef={fileRef} composerHasContent={true} showStopButton={stopping} /></section>
    <section id="cards-host"><div className="jx-lib"><section className="jx-libList"><div className="jx-libRows">{[1, 2, 3].map(i => <article key={i} className="jx-row"><span className="jx-rowTitle">{'LongAgentName'.repeat(20)}</span></article>)}</div></section></div>
    <div className="jx-page"><div><div className="jx-projectList">{[1, 2, 3].map(i => <article key={i} className="jx-row"><div className="jx-rowTitle">{'LongProjectName'.repeat(20)}</div></article>)}</div></div></div></section></>;
}
createRoot(document.getElementById('root')).render(<Fixture />);`,
});
await withBrowser(async (browser) => {
  for (const viewport of [1440, 360]) {
    for (const touch of [false, true]) {
      const { page, errors, close } = await openFixturePage(browser, {
        origin: 'https://containers.test', output, viewport: { width: viewport, height: 900 }, pageOptions: { hasTouch: touch },
        serveChunks: true, doctype: true,
        style: '*{box-sizing:border-box}html,body,#root{height:auto;overflow:auto}body{margin:0;font:15px Arial;background:var(--color-bg-container);color:var(--color-text)}#toolbar-host,#cards-host{width:800px;margin:20px}#toolbar-host{border:1px solid var(--color-border)}#cards-host>div{height:auto;min-height:0}',
        onRoute: (url, route) => url.pathname.includes('tool-approval') ? route.fulfill({ json: { mode: 'ask' } }) : false,
      });
      await page.locator('.jx-composerCtx-close').first().waitFor();
      for (const theme of ['light', 'dark']) {
        await page.evaluate(t => { document.documentElement.dataset.theme = t; }, theme); await page.waitForTimeout(200);
        for (const width of [220, 240, 280, 320, 384, 400, 400.5, 480, 500, 500.5, 620, 620.5, 800].filter(w => w <= viewport - 40)) {
          await page.evaluate(({ w, t }) => { document.documentElement.dataset.theme = t; for (const el of document.querySelectorAll('#toolbar-host,#cards-host')) el.style.width = w + 'px'; }, { w: width, t: theme });
          const issues = await page.evaluate(isTouch => {
            const problems = [], host = document.querySelector('#toolbar-host').getBoundingClientRect();
            const buttons = [...document.querySelectorAll('.jx-composerToolbar button')].filter(el => el.getBoundingClientRect().width > 0);
            for (const button of buttons) {
              button.scrollIntoView({ block: 'nearest', inline: 'nearest' });
              const r = button.getBoundingClientRect(), name = button.getAttribute('aria-label') || button.title || button.className;
              if (r.left < host.left || r.right > host.right || r.bottom > host.bottom) problems.push('escaped: ' + name);
              if (isTouch && (r.width < 43.9 || r.height < 43.9)) problems.push('small touch target: ' + name);
              const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
              if (hit !== button && !button.contains(hit)) problems.push('occluded: ' + name);
              const send = document.querySelector('.jx-sendBtn').getBoundingClientRect();
              if (Math.abs((r.top + r.height / 2) - (send.top + send.height / 2)) > 1) problems.push('wrapped: ' + name);
              for (const other of buttons) {
                if (other === button) continue;
                const b = other.getBoundingClientRect(), otherHit = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
                if (otherHit !== other && !other.contains(otherHit)) continue;
                if (Math.min(r.right, b.right) - Math.max(r.left, b.left) > 1 && Math.min(r.bottom, b.bottom) - Math.max(r.top, b.top) > 1) problems.push('overlap: ' + name);
              }
            }
            const bar = document.querySelector('.jx-composerBar');
            if (bar.hasAttribute('data-compact')) {
              for (const label of bar.querySelectorAll('.jx-composerChip-label,.jx-modelEffortAside,.jx-composerBar .jx-chevron')) if (label.getBoundingClientRect().width > 0) problems.push('compact label visible');
              if (document.querySelector('.jx-modelEffortCompactIcon').getBoundingClientRect().width === 0) problems.push('model icon missing');
            }
            for (const grid of document.querySelectorAll('#cards-host .jx-libRows,#cards-host .jx-projectList')) if (grid.scrollWidth > grid.clientWidth + 1) problems.push('grid overflow: ' + grid.className);
            return problems;
          }, touch);
          assert.deepEqual(issues, [], JSON.stringify({ width, touch, theme }));
        }
      }
      await page.evaluate(() => { document.querySelector('#toolbar-host').style.width = '3000px'; });
      await page.waitForFunction(() => !document.querySelector('.jx-composerBar').hasAttribute('data-compact'));
      assert.equal(await page.evaluate(() => { const label = document.querySelector('.jx-modelEffortBtn .jx-composerChip-label'); return label.clientWidth >= label.scrollWidth && getComputedStyle(label).textOverflow !== 'ellipsis'; }), true, 'full model name is visible without ellipsis when space permits');
      assert.equal(await page.evaluate(() => { const host = document.querySelector('#toolbar-host').getBoundingClientRect(); return [...document.querySelectorAll('.jx-composerToolbar button')].every(el => { const r = el.getBoundingClientRect(); return r.left >= host.left && r.right <= host.right; }); }), true, 'expanded controls fit after labels return');
      await page.evaluate(() => { document.querySelector('#toolbar-host').style.width = '900px'; });
      await page.waitForFunction(() => document.querySelector('.jx-composerBar').hasAttribute('data-compact'));
      assert.equal(await page.locator('.jx-modelEffortCompactIcon').isVisible(), true, 'long model switches to an icon instead of truncating');
      await page.evaluate(() => { document.querySelector('#toolbar-host').style.width = '320px'; });
      await page.waitForFunction(() => document.querySelector('.jx-composerBar').hasAttribute('data-compact'));
      await page.screenshot({ path: resolve(output, (touch ? 'touch-' : 'desktop-') + viewport + '.png'), fullPage: true });
      await page.evaluate(() => { document.querySelector('#toolbar-host').style.width = '240px'; });
      await page.locator('.jx-composerCtx-close').first().focus();
      const tabbed = [];
      for (let i = 0; i < 10; i++) { tabbed.push(await page.evaluate(() => document.activeElement?.getAttribute('aria-label'))); await page.keyboard.press('Tab'); }
      assert.equal(new Set(tabbed.filter(l => l?.startsWith('关闭'))).size, 3);
      await page.getByRole('button', { name: '发送', exact: true }).click();
      assert.equal(await page.locator('html').getAttribute('data-sent'), 'yes');
      await page.getByRole('button', { name: '中止', exact: true }).click();
      assert.equal(await page.locator('html').getAttribute('data-stopped'), 'yes');
      await page.locator('.jx-composerCtx-close').first().click();
      assert.equal(await page.locator('.jx-composerCtx-close').count(), 2);
      await page.getByRole('button', { name: '添加文件', exact: true }).click();
      await page.getByRole('menu').waitFor(); await page.keyboard.press('Escape');
      assert.deepEqual(errors, []); await close();
    }
  }
  console.log('Container layout: single-row icons, label restoration, width/theme/pointer cases, long names, grids, hit targets, keyboard exits, send/stop and menu passed');
});
