import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { withHttpFixturePage } from './lib/browser-harness.mjs';

let permitted = true, configured = false, fail = false, invalidAudio = false, requests = 0, delayed = false, release;

await withHttpFixturePage({
  name: 'voice-input-browser', entryPoints: ['scripts/voice-browser-fixture.tsx'], splitting: true,
  viewport: { width: 1100, height: 700 },
  extra: { alias: { '@hugagent/workbench-protocol': resolve('../../packages/workbench-protocol/dist/index.js') } },
  plugins: [{ name: 'worklet-url', setup(b) { b.onResolve({ filter: /\?url$/ }, () => ({ path: 'worklet', namespace: 'voice' })); b.onLoad({ filter: /.*/, namespace: 'voice' }, () => ({ contents: 'export default "/capture.worklet.js"', loader: 'js' })); } }],
  launchOptions: { args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'] },
  onConsole: msg => { if (msg.type() === 'error') console.log('browser:', msg.text()); },
  initScript: () => {
    const original = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = async constraints => {
      if (window.denyMic) throw new DOMException('denied', 'NotAllowedError');
      const stream = await original(constraints); window.voiceTest.streams.push(stream);
      if (window.holdMic) await new Promise(r => { window.releaseMic = r; });
      return stream;
    };
  },
  onRequest: async (req, res, url) => {
    if (url.pathname !== '/capture.worklet.js') return false;
    res.writeHead(200, { 'Content-Type': 'text/javascript' });
    res.end(await readFile('src/components/voice/capture.worklet.js'));
  },
  beforeGoto: async ({ page, origin }) => {
    await page.route(`${origin}/api/**`, async route => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/audio/status')) return route.fulfill({ json: { code: 0, data: { allowed: permitted, configured: permitted && configured, max_seconds: 120 } } });
      if (path.endsWith('/audio/transcriptions')) {
        requests++; const data = route.request().postDataBuffer();
        assert.equal(data.toString('ascii', 0, 4), 'RIFF'); assert.equal(data.readUInt32LE(24), 16000); assert.ok(data.length > 4844); assert.equal(route.request().headers()['content-type'], 'audio/wav');
        if (delayed) await new Promise(r => { release = r; });
        return route.fulfill({ status: invalidAudio ? 422 : fail ? 502 : 200, json: invalidAudio ? { detail: '未识别到语音，请重新录音' } : fail ? { detail: '音频模型暂不可用' } : { code: 0, data: { text: '语音文字', duration_seconds: 1 } } }).catch(() => {});
      }
      return route.fulfill({ json: { code: 0, data: { mode: 'ask', agents: [], skills: [], mcp: [], models: [], main_agent: {}, vision: {}, user_model_switch: { models: [] } } } });
    });
  },
}, async ({ page, errors, origin }) => {
  const mic = () => page.getByRole('button', { name: '语音输入', exact: true }), finish = () => page.getByRole('button', { name: '完成录音', exact: true });
  const stopped = async () => assert.equal(await page.evaluate(() => window.voiceTest.streams.every(s => s.getTracks().every(t => t.readyState === 'ended'))), true);
    await mic().waitFor();
    await page.evaluate(() => window.voiceTest.permission(false)); await mic().waitFor({ state: 'hidden' });
    assert.equal(await page.evaluate(() => window.voiceTest.streams.length), 0);
    await page.evaluate(() => window.voiceTest.permission(true)); await mic().waitFor();
    await mic().click(); await page.getByRole('alert').filter({ hasText: '尚未配置' }).waitFor();
    assert.equal(await page.evaluate(() => window.voiceTest.streams.length), 0);
    await page.getByRole('button', { name: '关闭', exact: true }).click(); configured = true;
    await page.evaluate(() => { window.voiceTest.set('前文后文'); window.voiceTest.attachment(); });
    await page.waitForTimeout(100); await page.evaluate(() => window.voiceTest.cursor(3));
    await mic().click(); await finish().waitFor({ timeout: 12000 }); await page.waitForTimeout(700);
    await finish().click(); await mic().waitFor();
    assert.equal(await page.evaluate(() => window.voiceTest.text()), '前文 语音文字 后文'); await stopped();
    assert.ok(await page.getByText('kept.txt', { exact: false }).count());
    await page.evaluate(() => window.voiceTest.undo()); await page.waitForTimeout(50);
    assert.equal(await page.evaluate(() => window.voiceTest.text()), '前文后文');
    await page.evaluate(() => window.voiceTest.set('helloworld')); await page.waitForTimeout(100); await page.evaluate(() => window.voiceTest.cursor(6));
    await mic().click(); await finish().waitFor(); await page.waitForTimeout(400); await finish().click(); await mic().waitFor();
    assert.equal(await page.evaluate(() => window.voiceTest.text()), 'hello 语音文字 world');
    assert.equal(await page.evaluate(() => window.voiceTest.selection()), 11);
    invalidAudio = true; await mic().click(); await finish().waitFor(); await page.waitForTimeout(400); await finish().click(); await page.getByRole('alert').waitFor();
    const invalidCount = requests; await page.getByRole('button', { name: '重试', exact: true }).click(); await finish().waitFor();
    assert.equal(requests, invalidCount); invalidAudio = false; await page.getByRole('button', { name: '取消录音' }).click(); await stopped();
    const count = requests; await mic().click(); await finish().waitFor(); await page.keyboard.press('Escape'); await mic().waitFor(); await stopped(); assert.equal(requests, count);
    await page.evaluate(() => { window.denyMic = true; }); await mic().click(); await page.getByRole('alert').filter({ hasText: '权限被拒绝' }).waitFor();
    await page.evaluate(() => { window.denyMic = false; }); await page.getByRole('button', { name: '重试', exact: true }).click(); await finish().waitFor(); await page.waitForTimeout(400); await page.getByRole('button', { name: '取消录音' }).click(); await stopped();
    fail = true; await mic().click(); await finish().waitFor(); await page.waitForTimeout(400); await finish().click(); await page.getByRole('alert').waitFor(); await stopped(); fail = false;
    await page.getByRole('button', { name: '重试', exact: true }).click(); await mic().waitFor(); assert.match(await page.evaluate(() => window.voiceTest.text()), /语音文字/);
    delayed = true; await mic().click(); await finish().waitFor(); await page.waitForTimeout(400); await finish().click(); await page.getByRole('status').filter({ hasText: '正在转写' }).waitFor();
    await page.evaluate(() => window.voiceTest.set('用户新的输入')); while (!release) await page.waitForTimeout(10); release(); release = undefined; delayed = false;
    await page.getByRole('textbox', { name: '转写结果' }).waitFor(); assert.equal(await page.evaluate(() => window.voiceTest.text()), '用户新的输入');
    await page.getByRole('button', { name: '插入文字', exact: true }).click(); await mic().waitFor(); assert.match(await page.evaluate(() => window.voiceTest.text()), /语音文字/);
    delayed = true; await mic().click(); await finish().waitFor(); await page.waitForTimeout(400); await finish().click(); while (!release) await page.waitForTimeout(10);
    await page.evaluate(() => window.voiceTest.switch()); release(); release = undefined; delayed = false; await mic().waitFor(); await stopped(); assert.equal(await page.evaluate(() => window.voiceTest.text()), '');
    await page.evaluate(() => { window.holdMic = true; }); await mic().click(); await page.getByRole('button', { name: '取消录音' }).waitFor();
    await page.waitForFunction(() => !!window.releaseMic); await page.getByRole('button', { name: '取消录音' }).click(); await page.evaluate(() => window.releaseMic()); await page.waitForTimeout(100); await stopped();
    assert.equal(await finish().count(), 0);
    await page.setViewportSize({ width: 360, height: 740 });
    await page.evaluate(() => { window.holdMic = false; }); await mic().click(); await finish().waitFor();
    const cancelBounds = await page.getByRole('button', { name: '取消录音' }).boundingBox(); assert.ok(cancelBounds.x >= 0 && cancelBounds.x + cancelBounds.width <= 360);
    permitted = false; await finish().waitFor({ state: 'hidden', timeout: 10000 }); await page.waitForFunction(() => window.voiceTest.streams.every(s => s.getTracks().every(t => t.readyState === 'ended'))); await stopped(); assert.equal(await mic().count(), 0);
    assert.deepEqual(errors, []);
    console.log('Voice input: permission, unconfigured, microphone PCM, cursor/undo/attachments, cancel, denied and late access, retry, edited draft, navigation and narrow layout passed');
});
