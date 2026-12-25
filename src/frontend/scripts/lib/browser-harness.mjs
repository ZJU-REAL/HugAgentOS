import { build } from 'esbuild';
import { createServer } from 'node:http';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { basename, extname, resolve } from 'node:path';
import { browserFixturePlugin } from '../browser-fixture-plugin.mjs';

const DEFAULT_FONT_LOADERS = { '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl' };
const DEFAULT_SVG_BODY = '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24"/>';

const DEFAULT_ORIGIN = 'https://fixture.test';
const MIME = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.png': 'image/png' };

export async function loadChromium() {
  const mod = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
  return (mod.default || mod).chromium;
}

export function defaultExecutablePath() {
  return process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || process.env.PLAYWRIGHT_CHROMIUM || process.env.CHROMIUM_EXECUTABLE || undefined;
}

export async function buildFixture({
  name, output, contents, resolveDir = process.cwd(), entryPoints, outfile, outdir, plugins = [], useFixturePlugin = false,
  define = { 'import.meta.env': '{}' }, loader = DEFAULT_FONT_LOADERS, format = 'esm',
  jsx = 'automatic', target, splitting = false, cleanDir = false,
  write = true, writeHtml, extra = {},
}) {
  const dir = output || resolve('node_modules/.tmp', name || 'fixture');
  if (write) {
    if (cleanDir) await rm(dir, { recursive: true, force: true });
    await mkdir(dir, { recursive: true });
  }
  const finalPlugins = useFixturePlugin ? [browserFixturePlugin, ...plugins] : plugins;
  const opts = {
    bundle: true, format, jsx, define, loader, write,
    // packages/* are linked by path. Their react must be this app's, whether they installed
    // their own copy or, as in CI, none: `resolve.dedupe` does the same in vite.config.ts.
    alias: Object.fromEntries(['react', 'react-dom'].map((name) => [name, resolve('node_modules', name)])),
    ...(finalPlugins.length ? { plugins: finalPlugins } : {}),
    ...(target ? { target } : {}),
    ...extra,
  };
  if (entryPoints) opts.entryPoints = entryPoints;
  else opts.stdin = { contents, resolveDir, loader: 'tsx' };
  if (splitting) { opts.outdir = outdir || dir; opts.entryNames = extra.entryNames || 'fixture'; opts.splitting = true; }
  else if (outdir) opts.outdir = outdir;
  else if (write) opts.outfile = outfile || resolve(dir, 'fixture.js');
  const result = await build(opts);
  if (write && writeHtml) {
    const htmlBody = typeof writeHtml === 'string' ? writeHtml : renderHtml(writeHtml === true ? {} : writeHtml);
    await writeFile(resolve(dir, 'index.html'), htmlBody);
  }
  const assets = result.outputFiles ? new Map(result.outputFiles.map((f) => ['/' + basename(f.path), f.text])) : null;
  return { output: dir, jsPath: opts.outfile || resolve(dir, 'fixture.js'), cssPath: resolve(dir, 'fixture.css'), assets };
}

export function renderHtml({ css = true, style = '', head = '', body = '<div id="root"></div>', script = '/fixture.js', doctype = false } = {}) {
  const cssTag = css ? '<link rel="stylesheet" href="/fixture.css">' : '';
  const styleTag = style ? `<style>${style}</style>` : '';
  return `${doctype ? '<!doctype html>' : ''}<html><head><meta charset="utf-8">${cssTag}${styleTag}${head}</head><body>${body}<script type="module" src="${script}"></script></body></html>`;
}

export async function serveFixtureRoutes(
  page, origin,
  { output, html, onRoute, svgBody = DEFAULT_SVG_BODY, fallbackApi = true, apiJson = { code: 0, data: [] }, serveChunks = false },
) {
  const htmlBody = typeof html === 'string' ? html : renderHtml(html);
  await page.route(origin.endsWith('/') ? origin + '**' : origin + '/**', async (route) => {
    const url = new URL(route.request().url());
    const pathname = url.pathname;
    if (pathname === '/fixture.js' || (serveChunks && /^\/[\w.-]+\.js$/.test(pathname))) {
      return route.fulfill({ contentType: 'text/javascript', body: await readFile(resolve(output, pathname.slice(1))) });
    }
    if (pathname === '/fixture.css') {
      return route.fulfill({ contentType: 'text/css', body: await readFile(resolve(output, 'fixture.css')) });
    }
    if (onRoute) {
      const handled = await onRoute(url, route);
      if (handled !== false) return;
    }
    if (fallbackApi && pathname.startsWith('/api')) return route.fulfill({ json: apiJson });
    if (svgBody && pathname.endsWith('.svg')) return route.fulfill({ contentType: 'image/svg+xml', body: svgBody });
    return route.fulfill({ contentType: 'text/html', body: htmlBody });
  });
}

/** Fulfil a request for the /config single-page app from a Vite build directory. */
export async function serveConsoleDist(route, dist) {
  const { pathname } = new URL(route.request().url());
  const file = pathname.startsWith('/config') ? 'index.html' : pathname.slice(1);
  try { await route.fulfill({ body: await readFile(resolve(dist, file)), contentType: MIME[extname(file)] || 'application/octet-stream' }); }
  catch { await route.fulfill({ status: 404, body: '' }); }
}

/** Generic answers for the requests the app makes while booting, by path. */
export function appBootApiData(path) {
  if (path.endsWith('/auth/session/check')) return { user_id: 'e2e-user', username: 'e2e', display_name: 'E2E' };
  if (path.endsWith('/meta/edition')) return { edition: 'ee', features: {}, license: {} };
  if (path.endsWith('/catalog')) return { skills: [], mcp: [], agents: [], kb: [] };
  if (path.endsWith('/sync-status')) return { ready: true, partial: false };
  if (/chats|tasks|notifications|models|agents|installed|contributions|automations|teams|folders|skills/.test(path)) return { items: [], models: [], count: 0 };
  return {};
}

export async function withBrowser(fn, launchOptions = {}) {
  const chromium = await loadChromium();
  const executablePath = 'executablePath' in launchOptions ? launchOptions.executablePath : defaultExecutablePath();
  const browser = await chromium.launch({ headless: true, ...launchOptions, ...(executablePath ? { executablePath } : {}) });
  try { return await fn(browser); } catch (error) {
    for (const page of browser.contexts().flatMap((context) => context.pages())) {
      const text = await page.locator('body').innerText({ timeout: 1000 }).catch(() => '');
      console.error('Page at failure:', page.url(), text.slice(-2000));
    }
    throw error;
  } finally { await browser.close(); }
}

async function newPage(browser, { viewport, pageOptions = {}, contextOptions, timeout, logPageErrors = false, initScript, onConsole }) {
  const context = contextOptions ? await browser.newContext({ ...(viewport ? { viewport } : {}), ...contextOptions }) : null;
  const page = context ? await context.newPage() : await browser.newPage({ ...(viewport ? { viewport } : {}), ...pageOptions });
  if (timeout) page.setDefaultTimeout(timeout);
  if (initScript) await page.addInitScript(initScript);
  const errors = [];
  page.on('pageerror', (e) => { errors.push(e.message); if (logPageErrors) console.error(e.message); });
  if (onConsole) page.on('console', onConsole);
  return { page, context, errors };
}

export async function withPage(options, fn) {
  if (typeof options === 'function') { fn = options; options = {}; }
  return withBrowser(async (browser) => fn({ browser, ...await newPage(browser, options) }), options.launchOptions);
}

export async function withHttpServer(handler, opts, fn) {
  if (typeof opts === 'function') { fn = opts; opts = {}; }
  const { host = '127.0.0.1', port = 0 } = opts || {};
  const server = createServer(handler);
  await new Promise((done) => server.listen(port, host, done));
  const actualPort = server.address().port;
  try {
    return await fn({ server, port: actualPort, origin: `http://${host}:${actualPort}` });
  } finally {
    await new Promise((done) => server.close(done));
  }
}

/** Build the fixture bundle, then open it in a page whose origin is served by `serveFixtureRoutes`. */
export async function withFixturePage(options, fn) {
  const { output } = await buildFixture(options);
  return withBrowser(async (browser) => {
    const { page, context, errors } = await openFixturePage(browser, { ...options, output, serveChunks: options.serveChunks || Boolean(options.splitting) });
    return fn({ page, browser, context, output, errors, origin: options.origin ?? DEFAULT_ORIGIN });
  }, options.launchOptions);
}

export async function withHttpFixturePage(options, fn) {
  const {
    host = '127.0.0.1', port = 0, viewport, pageOptions = {}, contextOptions, launchOptions = {},
    html, style, head, body, css = true, doctype = false, onRequest, fallbackApi = true,
    apiJson = { code: 0, data: [] }, serveChunks = false, goto = true,
    logPageErrors = false, beforeGoto, initScript, onConsole, timeout, ...buildOpts
  } = options;
  const built = await buildFixture(buildOpts);
  const resolvedHtml = html !== undefined ? html : renderHtml({ css, style, head, body, doctype });
  const allowChunks = serveChunks || Boolean(buildOpts.splitting);
  return withHttpServer(async (req, res) => {
    const url = new URL(req.url || '/', `http://${host}`);
    const pathname = url.pathname;
    if (onRequest) {
      const handled = await onRequest(req, res, url);
      if (handled !== false) return;
    }
    if (built.assets && built.assets.has(pathname)) {
      res.writeHead(200, { 'Content-Type': pathname.endsWith('.css') ? 'text/css' : 'text/javascript' });
      res.end(built.assets.get(pathname));
      return;
    }
    if (pathname === '/fixture.js' || (allowChunks && /^\/[\w.-]+\.js$/.test(pathname))) {
      try {
        res.writeHead(200, { 'Content-Type': 'text/javascript' });
        res.end(await readFile(resolve(built.output, pathname.slice(1))));
      } catch { res.writeHead(404); res.end(); }
      return;
    }
    if (pathname === '/fixture.css') {
      try {
        res.writeHead(200, { 'Content-Type': 'text/css' });
        res.end(await readFile(resolve(built.output, 'fixture.css')));
      } catch { res.writeHead(404); res.end(); }
      return;
    }
    if (fallbackApi && pathname.startsWith('/api')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(apiJson));
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(resolvedHtml);
  }, { host, port }, ({ server, port: actualPort, origin }) =>
    withPage({ viewport, pageOptions, contextOptions, launchOptions, timeout, logPageErrors, initScript, onConsole }, async ({ page, browser, context, errors }) => {
      if (beforeGoto) await beforeGoto({ page, browser, context, output: built.output, errors, origin, port: actualPort, server });
      if (goto) await page.goto(origin + '/');
      return fn({ page, browser, context, output: built.output, errors, origin, port: actualPort, server });
    }),
  );
}

export async function openFixturePage(browser, options) {
  const {
    origin = DEFAULT_ORIGIN, output, html, style, head, body, css = true, doctype = false, onRoute, svgBody,
    fallbackApi, apiJson, serveChunks, goto = true, beforeGoto,
  } = options;
  const { page, context, errors } = await newPage(browser, options);
  await serveFixtureRoutes(page, origin, {
    output, html: html ?? renderHtml({ css, style, head, body, doctype }), onRoute, svgBody, fallbackApi, apiJson, serveChunks,
  });
  if (beforeGoto) await beforeGoto({ page, browser, context, output, errors, origin });
  if (goto) await page.goto(origin.endsWith('/') ? origin : origin + '/');
  return { page, context, errors, close: () => (context ? context.close() : page.close()) };
}
