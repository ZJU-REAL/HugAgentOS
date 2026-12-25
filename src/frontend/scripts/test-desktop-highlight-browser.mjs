import assert from 'node:assert/strict';
import { withHttpFixturePage } from './lib/browser-harness.mjs';

await withHttpFixturePage({
  name: 'desktop-highlight-browser',
  entryPoints: ['src/utils/syntaxHighlight.ts'],
  splitting: true,
  extra: { platform: 'browser', entryNames: '[name]' },
  html: '<div id="target"></div><script type="module">import * as highlighter from "/syntaxHighlight.js";window.highlighter=highlighter;</script>',
}, async ({ page }) => {
  await page.waitForFunction(() => !!window.highlighter);
  await page.evaluate(() => {
    const code = 'program example\nprint *, "<script>"\nend program example';
    const html = window.highlighter.highlightSyntax(code, 'fortran');
    document.querySelector('#target').innerHTML = window.highlighter.lazyHighlightedHtml(
      `<pre><code class="hljs language-fortran">${html}</code></pre>`, 'fortran');
  });
  await page.waitForSelector('code .hljs-keyword');
  assert.equal(await page.locator('code').textContent(), 'program example\nprint *, "<script>"\nend program example');
  assert.equal(await page.locator('#target script').count(), 0);
  console.log('Lazy uncommon grammar renders safely without a React subscriber.');
});
