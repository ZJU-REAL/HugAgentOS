/** Message copy → native paste must preserve content without HTML layout blank lines. */
import assert from 'node:assert/strict';
import { withComposerFixture } from './lib/composer-fixture.mjs';

await withComposerFixture({
  name: 'composer-clipboard-browser',
  origin: 'http://127.0.0.1:4193',
  logPageErrors: true,
  extraImports: "import { messageClipboard } from './src/components/chat/messageClipboard';",
  extraSmoke: "clipboard: messageClipboard, message: m => { const s = useChatStore.getState(); useChatStore.setState({ store: { ...s.store, chats: { ...s.store.chats, source: { ...s.store.chats.source, messages: [m] } } } }); }, ",
}, async ({ page, editor, errors, set, input, sent, paste, readClipboard, settleSelection }) => {
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await set('对这里的每一个LDBH的职责争议进行排查，然后新增一列是否存在职责争议。');
  await editor.press('Enter');
  await page.locator('.jx-msg.user').first().hover();
  await page.getByRole('button', { name: '复制内容', exact: true }).first().click();
  await page.getByRole('button', { name: '已复制', exact: true }).first().waitFor();
  const copied = await readClipboard();
  assert.equal(copied.text, '对这里的每一个LDBH的职责争议进行排查，然后新增一列是否存在职责争议。');
  await editor.click(); await editor.press('ControlOrMeta+v');
  assert.equal(await input(), copied.text);
  assert.equal(await editor.locator('p').count(), 1, 'copy button roundtrip does not add empty paragraphs');

  for (const html of ['\n\n<p>正文</p>\n\n', '<div>\n\n<p>正文</p>\n\n</div>', '<!--StartFragment-->\n<p>正文</p>\n<!--EndFragment-->', '<p>正文</p>\n', '\n正文\n\n', '<meta charset="utf-8">\n正文\n\n']) {
    await set(''); await paste('正文', html);
    assert.equal(await input(), '正文');
    assert.equal(await editor.locator('p').count(), 1);
    const gap = await editor.evaluate(el => el.querySelector('p').getBoundingClientRect().top - el.getBoundingClientRect().top - parseFloat(getComputedStyle(el).paddingTop));
    assert.ok(gap < 1, 'no blank lines above the first paragraph');
  }
  await set('');
  await paste('正文已复制', '\n\n<!--StartFragment--><span>正文</span><div><div><div><div><div><div><p><span>已复制</span></p></div></div></div></div></div></div><!--EndFragment-->\n\n');
  assert.equal(await input(), '正文\n\n已复制');
  assert.equal(await editor.locator(':scope > p').count(), 2);
  assert.equal(await editor.locator('br:not(.ProseMirror-trailingBreak)').count(), 0);

  for (const [html, expected, selector, count] of [
    ['<p>第一段</p>\n<p></p>\n<p>第二段</p>\n', /第一段[\s\S]*第二段/, 'p', 3],
    ['<p>第一行<br>第二行</p>\n', /^第一行  \n第二行$/, 'br', 1],
    ['<p><code>a  b</code></p>', /^`a  b`$/, 'code', 1],
    ['<pre><code>first\n  second\n\nlast</code></pre>\n', /first\n  second\n\nlast/, 'pre', 1],
    ['literal\n\n  next', /^literal next$/, 'p', 1],
  ]) {
    await set(''); await paste('fallback', html);
    assert.equal(await editor.locator(selector).count(), count);
    assert.match(await input(), expected);
  }
  await set('');
  await page.waitForFunction(() => document.querySelector('.jx-inputArea [contenteditable="true"]')?.textContent === '');
  await editor.evaluate(el => {
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'v', ctrlKey: true, shiftKey: true, bubbles: true }));
    const data = new DataTransfer(); data.setData('text/plain', '\nliteral\n\n  next\n\n');
    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
  });
  assert.equal(await editor.textContent(), 'literal  next');
  assert.equal(await editor.locator('br:not(.ProseMirror-trailingBreak)').count(), 5);

  for (const [html, text, selector] of [
    ['<br class="Apple-interchange-newline"><span>仓库 lint 也有</span><br class="Apple-interchange-newline">', '仓库 lint 也有', 'p'],
    ['<br class="Apple-interchange-newline"><ul><li>协议标识、消息结构校验。</li></ul><br class="Apple-interchange-newline">', '- 协议标识、消息结构校验。', 'ul'],
  ]) {
    await set(''); await paste('仓库 lint 也有', html);
    assert.equal(await input(), text);
    assert.equal(await editor.locator(':scope > ' + selector).count(), 1);
    assert.equal(await editor.locator(':scope > *').count(), 1, 'selection does not introduce boundary paragraphs');
    assert.equal(await editor.locator('br:not(.ProseMirror-trailingBreak)').count(), 0, 'selection metadata is not a hard break');
  }

  const copyMessage = async (message) => {
    await page.evaluate(m => { window.smoke.set(''); window.smoke.message({ uid: 'copy-case-' + Date.now(), ts: 1, isMarkdown: true, role: 'assistant', ...m }); }, message);
    const bubble = page.locator('.jx-msg').last();
    await bubble.hover();
    await bubble.getByRole('button', { name: '复制内容', exact: true }).click();
    await bubble.getByRole('button', { name: '已复制', exact: true }).waitFor();
    const plainText = await page.evaluate(async () => navigator.clipboard.readText());
    await editor.click(); await editor.press('ControlOrMeta+v');
    return plainText;
  };
  const assembly = await page.evaluate(() => {
    const part = 'a'.repeat(10_000), segments = Array.from({ length: 500 }, () => ({ type: 'text', content: part }));
    const start = performance.now();
    const result = window.smoke.clipboard({ uid: 'large', role: 'assistant', ts: 1, isMarkdown: false, content: '', segments });
    const elapsed = performance.now() - start;
    const expected = Array.from({ length: 500 }, () => part).join('\n\n');
    const boundary = window.smoke.clipboard({ uid: 'boundaries', role: 'assistant', ts: 1, isMarkdown: false,
      content: '', segments: [{ type: 'text', content: '\n'.repeat(100_000) + 'a' }, { type: 'text', content: 'b' }] });
    return { equal: result.plainText === expected, elapsed, boundary: boundary.plainText === '\n'.repeat(100_000) + 'a\n\nb' };
  });
  assert.equal(assembly.equal, true); assert.equal(assembly.boundary, true);
  console.log('500-segment 5 MB clipboard assembly: ' + assembly.elapsed.toFixed(1) + ' ms');

  for (const content of ['first\nsecond', 'first\n\nsecond', 'a  b\n  c']) {
    assert.equal(await copyMessage({ content, isMarkdown: false }), content);
    assert.equal(await editor.innerText(), content);
    await copyMessage({ role: 'user', content: await input() });
    assert.equal(await editor.innerText(), content, 'plain message whitespace survives repeated copying');
  }
  const headingDraft = await copyMessage({ content: 'a\nb\n===' });
  assert.equal(await editor.locator('h1').count(), 1);
  await copyMessage({ role: 'user', content: headingDraft });
  assert.equal(await editor.locator('h1').count(), 1, 'multiline Setext heading stays one heading');
  assert.equal(await editor.locator(':scope > *').count(), 1);

  const htmlExample = '<div>\na\nb\n</div>';
  assert.equal(await copyMessage({ role: 'user', content: htmlExample }), htmlExample);
  assert.equal(await editor.locator('pre code').textContent(), htmlExample);
  await copyMessage({ role: 'user', content: await input() });
  assert.equal(await editor.locator('pre code').textContent(), htmlExample);

  for (const content of ['\\# heading', '\\- item', '\\+ item', '1\\. literal']) {
    const first = await copyMessage({ content });
    assert.equal(await editor.locator(':scope > p').count(), 1);
    const visible = await editor.innerText();
    await copyMessage({ role: 'user', content: first });
    assert.equal(await editor.locator(':scope > p').count(), 1, 'literal block marker stays a paragraph');
    assert.equal(await editor.innerText(), visible);
  }
  const taskDraft = await copyMessage({ content: '3. [x] parent\n   - [ ] child\n4. regular' });
  assert.equal(await editor.locator('ol > li ul[data-type=taskList] > li').count(), 1);
  await copyMessage({ role: 'user', content: taskDraft });
  assert.equal(await editor.locator('ol > li ul[data-type=taskList] > li').count(), 1, 'ordered child remains a task');
  const deepDraft = await copyMessage({ content: '10. [x] root\n    99. [ ] parent\n        100. [x] child\n11. plain' });
  await copyMessage({ role: 'user', content: deepDraft });
  assert.equal(await editor.locator('ol ol ol > li[data-checked=true]').count(), 1);
  assert.equal(await input(), deepDraft, 'multidigit task nesting is stable');
  const fenceDraft = await copyMessage({ content: '~~~~md\n```js\nexample\n```\n~~~~' });
  assert.equal(await editor.locator('pre code').textContent(), '```js\nexample\n```');
  await copyMessage({ role: 'user', content: fenceDraft });
  assert.equal(await editor.locator('pre').count(), 1);
  assert.equal(await editor.locator('pre code').textContent(), '```js\nexample\n```', 'inner fences remain code text');

  for (const html of ['<p><code>a<br>b</code></p>', '<pre><code>a<br>b</code></pre>']) {
    await set(''); await paste('a\nb', html);
    const check = () => html.startsWith('<pre>') ? editor.locator('pre code').textContent().then(t => assert.equal(t, 'a\nb')) : editor.locator('br:not(.ProseMirror-trailingBreak)').count().then(c => assert.equal(c, 1));
    await check();
    await copyMessage({ role: 'user', content: await input() });
    await check();
  }

  assert.equal(await copyMessage({ content: '请执行 ssh root@<span>192.0.2.10</span>' }), '请执行 ssh root@192.0.2.10');
  assert.equal(await editor.innerText(), '请执行 ssh root@192.0.2.10');
  assert.equal(await input(), '请执行 ssh root@192.0.2.10');
  assert.equal(await editor.locator('p').count(), 1);
  assert.equal(await editor.locator('a').count(), 0, 'SSH destination is not a mail link');

  assert.equal(await copyMessage({ content: 'fallback', segments: [
    { type: 'text', content: '' }, { type: 'text', content: '第一段\n\n' },
    { type: 'text', content: '' }, { type: 'text', content: '第二段' }, { type: 'text', content: '' },
  ] }), '第一段\n\n第二段', 'empty stream segments and existing separators do not add blanks');
  assert.equal(await input(), '第一段\n\n第二段');
  assert.equal(await editor.locator('p').count(), 2);

  for (const [content, expected, selector, count] of [
    ['<div>\n<p>第一段</p>\n<p>第二段</p>\n</div>\n', '第一段\n\n第二段', 'p', 2],
    ['第一行\n第二行', '第一行  \n第二行', 'br', 1],
    ['**粗体** 与 *斜体*', '**粗体** 与 *斜体*', 'strong', 1],
    ['- 第一项\n- 第二项', '- 第一项\n- 第二项', 'li', 2],
    ['- [x] 已完成\n- [ ] 待处理', '- [x] 已完成\n- [ ] 待处理', 'ul[data-type=taskList] > li', 2],
    ['- [x] 已完成\n- 普通条目', '- [x] 已完成\n- 普通条目', 'ul > li', 2],
    ['0. [x] 已完成\n1. [ ] 待处理', '0. [x] 已完成\n1. [ ] 待处理', 'ol > li', 2],
    ['3. [x] 已完成\n4. [ ] 待处理', '3. [x] 已完成\n4. [ ] 待处理', 'ol > li', 2],
    ['- [x] 主任务\n  - [ ] 子任务', '- [x] 主任务\n  - [ ] 子任务', 'ul input[type=checkbox]', 2],
    ['```html\n<span>代码</span>\n\n  tail\n```', '```html\n<span>代码</span>\n\n  tail\n```', 'pre', 1],
    ['`a  b`', '`a  b`', 'code', 1],
    ['`<span>代码</span>`', '`<span>代码</span>`', 'code', 1],
    ['[邮箱](mailto:person@example.com)', '[邮箱](mailto:person@example.com)', 'a[href^="mailto:"]', 1],
    ['[网站](https://example.com/)', '[网站](https://example.com/)', 'a', 1],
  ]) {
    assert.equal(await copyMessage({ content }), expected);
    assert.equal(await input(), expected);
    assert.equal(await editor.locator(selector).count(), count);
    assert.equal(await copyMessage({ role: 'user', content: expected }), expected);
    assert.equal(await input(), expected);
  }
  const table = '| a   | b   |\n| --- | --- |\n| c   | d   |';
  assert.equal(await copyMessage({ content: '| a | b |\n| --- | --- |\n| c | d |' }), table);
  assert.equal(await input(), table);
  assert.equal(await editor.locator('table').count(), 1);
  assert.equal(await editor.locator(':scope > p').count(), 0, 'table has no trailing placeholder');
  assert.equal(await copyMessage({ role: 'user', content: table }), table);
  assert.equal(await input(), table);
  assert.equal(await copyMessage({ content: '<p>第一段</p><p></p><p>第二段</p>' }), '第一段\n\n\n\n第二段');
  assert.equal(await editor.locator('p').count(), 3, 'authored empty paragraph remains');
  await copyMessage({ role: 'user', content: '<span>这是用户输入的 HTML 示例</span>' });
  assert.equal(await editor.innerText(), '<span>这是用户输入的 HTML 示例</span>');

  for (const command of ['ssh root@192.0.2.10', 'ssh deploy@example.com']) {
    await set(''); await editor.pressSequentially(command + ' ');
    assert.equal(await editor.locator('a').count(), 0);
    assert.equal(await input(), command + ' ');
    await editor.press('Enter');
    assert.equal((await sent()).at(-1), command + ' ');
    assert.equal(await copyMessage({ role: 'user', content: command }), command);
    assert.equal(await input(), command);
    assert.equal(await editor.locator('a').count(), 0);
    await set(''); await page.evaluate(c => navigator.clipboard.writeText(c), command);
    await editor.click(); await editor.press('ControlOrMeta+v');
    assert.equal(await input(), command);
    assert.equal(await editor.locator('a').count(), 0);
  }
  await set(''); await editor.pressSequentially('https://example.com ');
  assert.equal(await editor.locator('a').count(), 1, 'ordinary web URL autolinking remains');

  for (const [content, selector, expected] of [
    ['仓库 lint 也有', 'p', '仓库 lint 也有'],
    ['- 协议标识、消息结构校验。\n- 校验消息来源窗口。', 'li', '- 协议标识、消息结构校验。'],
  ]) {
    await page.evaluate(c => { window.smoke.set(''); window.smoke.message({ uid: 'selection-' + Date.now(), role: 'assistant', ts: 1, isMarkdown: true, content: c }); }, content);
    await page.waitForFunction(() => document.querySelector('.jx-inputArea [contenteditable="true"]')?.textContent === '');
    await page.locator('.jx-msgText').last().locator(selector).first().evaluate(el => {
      const range = document.createRange(); range.selectNodeContents(el);
      const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
    });
    await page.keyboard.press('ControlOrMeta+c');
    await editor.click(); await settleSelection(); await editor.press('ControlOrMeta+v');
    assert.equal(await input(), expected);
    assert.equal(await editor.locator(':scope > *').count(), 1, 'native selection paste has one content block');
    assert.equal(await editor.locator(':scope > p:empty').count(), 0);
  }
  await set(''); await paste('\n正文\n', '<p><br>正文<br></p>');
  assert.equal(await input(), '  \n正文  \n');
  assert.equal(await editor.locator('br:not(.ProseMirror-trailingBreak)').count(), 2);

  await set('正文');
  for (let cycle = 0; cycle < 4; cycle++) {
    await editor.click(); await editor.press('ControlOrMeta+a'); await editor.press('ControlOrMeta+c'); await editor.press('ControlOrMeta+v');
    assert.equal(await input(), '正文');
    assert.equal(await editor.locator('p').count(), 1);
  }
  assert.deepEqual(errors, []);
  console.log('PASS: native message copy/paste, HTML semantics, SSH text, code/paragraphs, task/mixed/ordered/nested lists, table boundaries and repeated roundtrip');
});
