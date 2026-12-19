/** Real composer gestures and message presentation; network is a fixture. */
import assert from 'node:assert/strict';
import { DOC_START, DOC_END, withComposerFixture } from './lib/composer-fixture.mjs';

await withComposerFixture({
  name: 'markdown-composer-browser',
  origin: 'http://127.0.0.1:4193',
}, async ({ page, editor, errors, set, input, sent, reset, settleSelection, paste, readClipboard }) => {
  await editor.pressSequentially('* first');
  await editor.press('Shift+Enter');
  await editor.pressSequentially('second');
  assert.equal(await editor.locator('ul > li').count(), 2, 'Enter continues Markdown lists');
  assert.equal((await sent()).length, 0);
  await editor.press('Shift+Enter');
  await editor.press('Shift+Enter');
  assert.equal(await editor.locator('ul > li').count(), 2, 'empty item exits list');
  await set('');

  // Clipboard paragraphs must join the cursor's line, as native paste does.
  await editor.pressSequentially('前文后文');
  await settleSelection();
  await editor.press('ArrowLeft'); await editor.press('ArrowLeft');
  await settleSelection();
  await paste('粘贴内容');
  assert.equal(await editor.innerText(), '前文粘贴内容后文', 'single-line paste must not add paragraphs');
  assert.equal(await input(), '前文粘贴内容后文');
  await editor.pressSequentially('继续输入');
  assert.equal(await editor.innerText(), '前文粘贴内容继续输入后文', 'paste leaves the cursor after inserted text');

  for (const clip of [
    { text: '粘贴内容', html: '' },
    { text: '**粘贴内容**', html: '', formatted: true },
    { text: '粘贴内容', html: '<p><strong>粘贴内容</strong></p>', formatted: true },
    { text: '粘贴内容', html: '<div><span>粘贴内容</span></div>' },
  ]) {
    for (const [position, expected] of [['start', '粘贴内容前文后文'], ['middle', '前文粘贴内容后文'], ['end', '前文后文粘贴内容'], ['selection', '前文粘贴内容']]) {
      await reset();
      await editor.pressSequentially('前文后文');
      await settleSelection();
      await editor.press(DOC_START);
      if (position !== 'start') { await editor.press('ArrowRight'); await editor.press('ArrowRight'); }
      if (position === 'end') await editor.press(DOC_END);
      if (position === 'selection') { await editor.press('Shift+ArrowRight'); await editor.press('Shift+ArrowRight'); }
      await settleSelection();
      await paste(clip.text, clip.html);
      assert.equal(await editor.innerText(), expected, 'single paragraph paste stays inline at ' + position);
      assert.equal(await editor.locator('p').count(), 1);
      assert.equal((await input()).includes('\n'), false);
      if (clip.formatted) assert.equal(await editor.locator('strong').innerText(), '粘贴内容');
    }
  }
  await reset();
  await editor.pressSequentially('前文后文');
  await settleSelection();
  await editor.press(DOC_START); await editor.press('ArrowRight'); await editor.press('ArrowRight');
  await settleSelection();
  await paste('第一行\n第二行');
  assert.equal(await editor.innerText(), '前文第一行\n第二行后文', 'real newlines remain without extra paragraph boundaries');
  assert.equal(await editor.locator('p').count(), 1);
  await reset();
  await paste('第一段\n\n第二段', '<p>第一段</p><p>第二段</p>');
  assert.equal(await editor.locator('p').count(), 2, 'multiple clipboard paragraphs stay separate');

  const tick3 = '`'.repeat(3);
  for (const clip of [
    { text: `${tick3}js\nlet x = 1\n${tick3}`, html: '', selector: 'pre' },
    { text: 'let x = 1', html: '<pre><code>let x = 1</code></pre>', selector: 'pre' },
    { text: '## 标题', html: '', selector: 'h2' },
    { text: '标题', html: '<h2>标题</h2>', selector: 'h2' },
    { text: '- 项目', html: '', selector: 'ul > li' },
  ]) {
    await reset();
    await editor.pressSequentially('前文后文');
    await settleSelection();
    await editor.press('ArrowLeft'); await editor.press('ArrowLeft');
    await settleSelection();
    await paste(clip.text, clip.html);
    assert.equal(await editor.locator(clip.selector).count(), 1, 'structural clipboard content retains its block');
    assert.doesNotMatch(await editor.locator(clip.selector).innerText(), /前文|后文/);
  }
  await reset();
  await editor.pressSequentially('1. first');
  await editor.press('Shift+Enter'); await editor.pressSequentially('second');
  await editor.press('Tab');
  assert.equal(await editor.locator('ol ol li').count(), 1, 'Tab nests a list item');
  await editor.press('Shift+Tab');
  assert.equal(await editor.locator('ol > li').count(), 2, 'Shift+Tab lifts a list item');
  await reset();
  await editor.pressSequentially('- [x] done');
  await editor.press('Shift+Enter'); await editor.pressSequentially('todo');
  assert.equal(await editor.locator('ul[data-type="taskList"] > li').count(), 2);
  assert.equal(await editor.locator('input[type="checkbox"]').nth(1).isChecked(), false, 'new task is unchecked');
  await editor.locator('input[type="checkbox"]').nth(1).click();
  await page.waitForFunction(() => /\[x\] todo/.test(window.smoke.state().input));
  assert.match(await input(), /\[x\] todo/);
  await reset();
  for (let level = 1; level <= 6; level++) {
    await editor.pressSequentially('#'.repeat(level) + ' Heading');
    assert.equal(await editor.locator('h' + level).innerText(), 'Heading');
    await editor.press('Shift+Enter'); await editor.pressSequentially('paragraph');
    assert.equal(await editor.locator('h' + level).innerText(), 'Heading', 'heading Enter starts a paragraph');
    await reset();
  }
  await editor.pressSequentially('> quote');
  await editor.press('Shift+Enter'); await editor.pressSequentially('continued');
  assert.match(await editor.locator('blockquote').innerText(), /continued/);
  await editor.press('Shift+Enter'); await editor.press('Shift+Enter');
  await editor.pressSequentially('outside');
  assert.doesNotMatch(await editor.locator('blockquote').innerText(), /outside/, 'empty quote exits');

  for (const [typed, sel, expected] of [['~~strike~~', 's', 'strike'], ['`code`', 'code', 'code']]) {
    await reset();
    await editor.pressSequentially(typed);
    assert.equal(await editor.locator(sel).innerText(), expected);
  }
  await reset();
  await editor.pressSequentially('[site](https://example.com)');
  assert.equal(await editor.locator('a').getAttribute('href'), 'https://example.com', 'Markdown links render while typing');
  await reset();
  await editor.pressSequentially('---');
  assert.equal(await editor.locator('hr').count(), 1);
  await reset();
  await paste('| A | B |\n| --- | --- |\n| one | two |');
  assert.equal(await editor.locator('table').count(), 1);
  await editor.locator('td').last().click();
  await editor.press('Tab');
  assert.equal(await editor.locator('tr').count(), 3, 'Tab at final table cell adds a row');
  assert.equal((await sent()).length, 0, 'structural gestures never send');
  await reset();
  await editor.pressSequentially('| **Header** | [Value](https://example.com/value) ![alt](https://example.com/table.png) |');
  await editor.press('Shift+Enter'); await editor.pressSequentially('| --- | --- |'); await editor.press('Shift+Enter');
  assert.equal(await editor.locator('table').count(), 1, 'typed pipe table converts after delimiter row');
  assert.equal(await editor.locator('table strong').innerText(), 'Header', 'table conversion preserves marks');
  assert.equal(await editor.locator('table a').first().getAttribute('href'), 'https://example.com/value');
  await page.waitForFunction(() => /https:\/\/example.com\/table.png/.test(window.smoke.state().input));
  assert.match(await input(), /https:\/\/example.com\/table.png/, 'table conversion keeps literal image destination');
  assert.equal((await sent()).length, 0);

  await reset();
  await editor.pressSequentially('**加粗**');
  await editor.locator('strong').waitFor({ timeout: 2000 });
  assert.equal(await editor.locator('strong').innerText(), '加粗');
  await page.waitForFunction(() => window.smoke.state().input === '**加粗**');
  assert.equal(await input(), '**加粗**');
  await editor.press('Enter');
  await page.locator('.jx-bubble.user strong').waitFor();
  assert.deepEqual(await sent(), ['**加粗**']);

  await editor.pressSequentially('normal');
  await editor.press('ControlOrMeta+a'); await editor.press('ControlOrMeta+b');
  assert.equal(await editor.locator('strong').innerText(), 'normal');
  await editor.press('ControlOrMeta+i'); await editor.locator('em').waitFor();
  await editor.press('ControlOrMeta+z'); assert.equal(await editor.locator('em').count(), 0);
  await editor.press('ControlOrMeta+Shift+z'); await editor.locator('em').waitFor();
  await editor.press('ControlOrMeta+a'); await editor.press('Backspace');
  await editor.pressSequentially('```'); await editor.press('Space');
  await editor.locator('pre').waitFor();
  await editor.pressSequentially('first'); await editor.press('Shift+Enter'); await editor.pressSequentially('  second');
  assert.equal((await sent()).length, 1, 'code Shift+Enter must not send');
  assert.match(await editor.locator('pre').innerText(), /first\n  second/);
  await editor.press('Enter');
  assert.equal((await sent()).length, 2);

  await paste('网页粗体 斜体\nline1\n  line2', '<p><strong>网页粗体</strong> <em>斜体</em></p><pre><code>line1\n  line2</code></pre>');
  assert.equal(await editor.locator('strong').innerText(), '网页粗体');
  await page.waitForFunction(() => /\*\*网页粗体\*\*/.test(window.smoke.state().input));
  assert.match(await input(), /\*\*网页粗体\*\*/);
  assert.match(await editor.locator('pre').innerText(), /line1\n  line2/);
  await editor.press(DOC_END); await editor.press('Enter');
  await page.reload();
  await page.locator('.jx-bubble.user strong').first().waitFor();
  assert.equal(await page.locator('.jx-bubble.user strong').last().innerText(), '网页粗体');
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.locator('.jx-msg.user').first().hover();
  await page.getByRole('button', { name: '复制内容', exact: true }).first().click();
  await page.getByRole('button', { name: '已复制', exact: true }).first().waitFor();
  const copied = await readClipboard();
  assert.equal(copied.text, '**加粗**');
  assert.match(copied.html, /<strong>加粗<\/strong>/);

  const edit = page.locator('.jx-editMessage [contenteditable="true"]');
  const openEdit = async () => {
    await page.locator('.jx-msg.user').first().hover();
    await page.getByRole('button', { name: '编辑消息', exact: true }).first().click();
    await edit.locator('strong').waitFor();
  };
  await openEdit();
  await edit.press('ControlOrMeta+a'); await edit.press('ControlOrMeta+i'); await edit.press('Enter');
  assert.match(await page.evaluate(() => window.smoke.edited), /加粗/);
  await openEdit();
  await edit.press('ControlOrMeta+a'); await edit.press('Backspace');
  await edit.pressSequentially('* edit first'); await edit.press('Shift+Enter'); await edit.pressSequentially('edit second');
  assert.equal(await edit.locator('ul > li').count(), 2, 'saved-message editor continues lists too');
  await edit.press('Enter');
  assert.match(await page.evaluate(() => window.smoke.edited), /edit first[\s\S]*edit second/);

  await set('[ref:e9] <script>alert(1)</script>');
  await editor.press('Enter');
  await page.waitForFunction(() => [...document.querySelectorAll('.jx-bubble.user')].at(-1)?.innerText.includes('[ref:e9]'), { timeout: 2000 });
  assert.match(await page.locator('.jx-bubble.user').last().innerText(), /\[ref:e9\]/);
  assert.equal(await page.locator('.jx-bubble.user script').count(), 0);

  await set('');
  await editor.pressSequentially('@测试');
  await page.getByRole('option').filter({ hasText: '测试智能体' }).click();
  await editor.locator('[data-chip="mention"]').waitFor();
  assert.equal(await page.evaluate(() => window.smoke.state().activeMention.id), 'test-agent');
  assert.equal((await input()).trim(), '', 'chip is not prompt text');
  await editor.press('Backspace');
  await page.waitForFunction(() => window.smoke.state().activeMention === null);
  await editor.press('ControlOrMeta+z');
  await editor.locator('[data-chip="mention"]').waitFor();
  await page.waitForFunction(() => window.smoke.state().activeMention?.id === 'test-agent');
  assert.equal(await page.evaluate(() => window.smoke.state().activeMention.id), 'test-agent', 'undo restores authoritative chip state');
  await editor.press('Home'); await editor.pressSequentially('| Header |');
  await editor.press('End'); await editor.press('Shift+Enter'); await editor.pressSequentially('| --- |'); await editor.press('Shift+Enter');
  assert.equal(await editor.locator('[data-chip="mention"]').count(), 1, 'table conversion cannot remove capability chips');

  await set('');
  await editor.pressSequentially('input');
  const sentBeforeIme = (await sent()).length;
  await editor.evaluate(el => el.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: '' })));
  await editor.press('Enter');
  assert.equal((await sent()).length, sentBeforeIme, 'IME confirmation does not send');
  await editor.evaluate(el => el.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '中文' })));
  await set('');
  await page.evaluate(() => navigator.clipboard.writeText('**literal**'));
  await editor.press('ControlOrMeta+Shift+v');
  if (process.platform === 'darwin') await editor.press('Meta+v');
  await page.waitForFunction(() => [...document.querySelectorAll('.jx-inputArea [contenteditable="true"]')].at(-1)?.innerText === '**literal**');
  assert.equal(await editor.locator('strong').count(), 0, 'plain paste bypasses Markdown and HTML conversion');
  assert.equal(await editor.innerText(), '**literal**');

  for (const [draft, pat, msg] of [
    ['before ![alt](https://example.com/a.png) after', /!\[alt\]\(https:\/\/example.com\/a.png\)/, 'unsupported image keeps URL and Markdown'],
    ['![alt][img]\n\n[img]: https://example.com/ref.png', /https:\/\/example.com\/ref.png/, 'reference image keeps resolved destination'],
    ['<strong>literal HTML</strong>', /<strong>literal HTML<\/strong>/, 'literal HTML preserved'],
  ]) {
    await set(draft);
    if (draft.startsWith('<strong>')) {
      assert.equal(await editor.locator('strong').count(), 0);
      assert.match(await editor.innerText(), pat);
    }
    await editor.press(DOC_END); await editor.pressSequentially('!');
    await page.waitForFunction((src) => new RegExp(src).test(window.smoke.state().input), pat.source);
    assert.match(await input(), pat, msg);
  }
  await set('```mermaid\ngraph TD; A-->B;\n```');
  await editor.press(DOC_END); await editor.press('Enter');
  await page.waitForFunction(() => [...document.querySelectorAll('.jx-bubble.user')].at(-1)?.innerText.includes('graph TD; A-->B;'), { timeout: 2000 });
  assert.match(await page.locator('.jx-bubble.user').last().innerText(), /graph TD; A-->B;/);
  await set('Secret draft'); await editor.press(DOC_END); await editor.pressSequentially(' previous-user');
  await page.evaluate(() => window.smoke.setUser('other-user'));
  await set('New user draft');
  await editor.press('ControlOrMeta+z');
  assert.equal(await editor.innerText(), 'New user draft', 'undo cannot restore previous account content');
  for (const markdown of ['* send list', '## send heading', '> send quote', '- [ ] send task', '| A | B |\n| --- | --- |\n| send | table |']) {
    await set(markdown); await editor.press(DOC_END); await editor.press('Enter');
    assert.match((await sent()).at(-1), /send/, 'Enter sends every Markdown structure');
  }
  await editor.pressSequentially('button send');
  await page.getByRole('button', { name: '发送', exact: true }).click();
  assert.equal((await sent()).at(-1), 'button send', 'send button is unchanged');
  assert.deepEqual(errors, []);
  console.log('PASS: lists/indentation/tasks/headings/quotes/links/tables, Markdown typing/send/history, shortcuts, code Enter/indentation, inline clipboard paste/cursor/selection/newlines, HTML paste, Markdown+HTML copy, rich editing, citation text, chip delete/undo, IME confirmation and plain paste');
});
