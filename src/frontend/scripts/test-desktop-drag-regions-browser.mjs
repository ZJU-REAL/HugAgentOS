/** Floating layers over the desktop title row stay clickable: every kind the app uses, opened over a full-width drag strip.
 *  The app's own rows and the real shell chrome are checked in test-desktop-proxy-browser.mjs. */
import assert from 'node:assert/strict';
import { swallowedByDragRegion } from './lib/drag-regions.mjs';
import { withFixturePage } from './lib/browser-harness.mjs';

const LAYERS = {
  'dialog': '.ant-modal-close', 'drawer': '.ant-drawer-close', 'toast': '.ant-message-notice button', 'notification': '.ant-notification-notice-close',
  'dropdown': '.ant-dropdown-menu-item', 'select': '.ant-select-item', 'date picker': '.ant-picker-cell', 'popover': '.ant-popover button',
  'image preview': '.ant-image-preview-close', 'selection toolbar': '.jx-selectionToolbar button',
};
await withFixturePage({
  name: 'desktop-drag-regions', viewport: { width: 1000, height: 640 },
  loader: { '.css': 'css', '.svg': 'dataurl', '.woff2': 'dataurl', '.woff': 'dataurl', '.ttf': 'dataurl' },
  contents: `
import { createRoot } from 'react-dom/client';
import { useState } from 'react';
import { Button, DatePicker, Drawer, Dropdown, Image, Modal, Popover, Select, message, notification } from 'antd';
import './src/styles/index';
import './src/components/common/selection/SelectionToolbar.css';
document.documentElement.dataset.desktopPlatform = 'windows';
const PIXEL = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';
const wide = { width: 200, position: 'absolute', top: 0, left: 300 };
function Fixture() {
  const [layer, setLayer] = useState('');
  window.__show = (name) => {
    message.destroy(); notification.destroy(); setLayer(name);
    if (name === 'toast') message.open({ content: <>Removed<Button type="link" size="small">Undo</Button></>, duration: 0 });
    if (name === 'notification') notification.open({ title: 'Done', description: 'Finished', duration: 0 });
  };
  return <><div className="jx-frameTop" style={{ height: 160 }} />
    <Modal open={layer === 'dialog'} title="File" footer={null} style={{ top: 16 }}>Body</Modal>
    <Drawer open={layer === 'drawer'} title="Run">Body</Drawer>
    {layer === 'dropdown' && <Dropdown open menu={{ items: [{ key: 'a', label: 'Rename' }] }}><span style={wide}>x</span></Dropdown>}
    {layer === 'select' && <Select open style={wide} options={[{ value: 'a', label: 'A' }]} />}
    {layer === 'date picker' && <DatePicker open style={wide} />}
    {layer === 'popover' && <Popover open placement="bottom" content={<Button>Apply</Button>}><span style={wide}>x</span></Popover>}
    {layer === 'image preview' && <Image src={PIXEL} preview={{ open: true }} />}
    {layer === 'selection toolbar' && <div className="jx-selectionToolbar jx-selectionToolbar--below" style={{ left: 300, top: 40 }}><button className="jx-selectionToolbarBtn">Copy</button></div>}
  </>;
}
createRoot(document.getElementById('root')).render(<Fixture />);
`,
}, async ({ page, errors }) => {
  await page.locator('.jx-frameTop').waitFor({ state: 'attached' });
  const failed = {};
  for (const [name, control] of Object.entries(LAYERS)) {
    await page.evaluate(layer => window.__show(layer), name);
    const target = page.locator(control).first();
    await target.waitFor();
    // Entrance animations move the panel; measure where it rests.
    await page.waitForFunction(() => document.getAnimations().every(a => a.playState !== 'running' || a.effect.getTiming().iterations === Infinity));
    const box = await target.boundingBox();
    assert.ok(box.y < 160, `${name} opens over the drag strip`);
    const swallowed = await page.evaluate(swallowedByDragRegion, control);
    if (swallowed.length) failed[name] = swallowed;
  }
  assert.deepEqual(failed, {}, 'layers over the title row receive their clicks');
  assert.deepEqual(errors, []);
  console.log(`PASS: ${Object.keys(LAYERS).length} kinds of floating layer are clickable over the window drag region`);
});
