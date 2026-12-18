// Shell pages: login, init, fixed init, setup, server config, close confirm.
// Templates are desktop/shared/pages/*; placeholder replacement order is unchanged from 1.0.x.
import { readFileSync } from 'node:fs';
import path from 'node:path';
import type { Brand, ProvisionMode } from '../contracts/index.ts';
import { injectAfterBody } from './chrome.ts';

export interface PageTemplates {
  shellCss: string;
  themeBootJs: string;
  login: string;
  init: string;
  initFixed: string;
  setup: string;
  closeConfirm: string;
  serverConfig: string;
  updateProgress: string;
}

export function loadPageTemplates(sharedDir: string): PageTemplates {
  const page = (name: string): string => readFileSync(path.join(sharedDir, 'pages', `${name}.html`), 'utf8');
  return {
    shellCss: page('shell-css'),
    themeBootJs: page('theme-boot-js'),
    login: page('login-html'),
    init: page('init-html'),
    initFixed: page('init-fixed-html'),
    setup: page('setup-html'),
    closeConfirm: page('close-confirm-html'),
    serverConfig: page('server-config-html'),
    updateProgress: readFileSync(path.join(sharedDir, 'update-progress.html'), 'utf8'),
  };
}

/** Default brand mark: blue square with the white product mark. */
export const DEFAULT_BRAND_MARK =
  '<span class="logo" aria-hidden="true"><svg viewBox="0 0 38 38"><path d="M38 34.2C38 36.3 36.3 38 34.2 38H3.8C1.7 38 0 36.3 0 34.2V3.8C0 1.7 1.7 0 3.8 0H34.2C36.3 0 38 1.7 38 3.8V34.2Z" fill="#126DFF"/><path fill-rule="evenodd" clip-rule="evenodd" d="M14.5888 7.77765C16.2401 7.14973 18.1314 7.84717 18.8512 9.33629L18.8813 9.40059L23.3166 19.1746L27.4553 17.3081C28.7126 16.7409 30.2298 17.1971 30.8786 18.3257L30.9103 18.3827C31.204 18.9283 31.256 19.5557 31.0576 20.1341L31.0315 20.2062L28.3231 27.2981C27.8528 28.5294 26.381 29.1787 25.0358 28.7482C24.3677 28.5344 23.826 28.0792 23.5357 27.4906L23.5045 27.4247L21.6269 23.288L8.74766 29.098C7.98987 29.4398 7.11299 29.4778 6.32588 29.2067L6.2419 29.1765L6.20584 29.1625L6.10859 29.1229C4.60563 28.4799 3.94394 26.8582 4.60616 25.4749L4.63717 25.4122L12.8735 9.28094C13.208 8.62579 13.7888 8.10382 14.5083 7.80942L14.5888 7.77765ZM16.1618 10.3778L8.30761 26.1502L20.6214 20.4547L16.1618 10.3778ZM27.6579 20.4883L25.0192 21.7538L26.2052 24.5325L27.6579 20.4883Z" fill="white"/><path opacity="0.2" d="M20.5686 20.3856L23.5069 19.054L24.7636 21.836L21.8251 23.1674L20.5686 20.3856Z" fill="#0062FF"/><circle cx="32.02" cy="14.12" r="1.92" fill="#19D3A7"/></svg></span>';

/** Minimal HTML attribute/text escaping. */
export function htmlEscape(value: string): string {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

export function brandMark(brand: Brand): string {
  if (brand.name === 'HugAgentOS' && brand.loginLogoUrl === '/icon.png') return DEFAULT_BRAND_MARK;
  return `<img class="logo" src="${htmlEscape(brand.loginLogoUrl)}" alt="${htmlEscape(brand.name)}" onerror="this.style.visibility='hidden'" />`;
}

/** Theme boot script inserted right after the first `<head>`, before any style. */
export function withThemeBoot(html: string, templates: PageTemplates, brand: Brand): string {
  const boot = templates.themeBootJs.replaceAll('__THEME_STORAGE_KEY__', brand.themeStorageKey);
  const index = html.indexOf('<head>');
  if (index < 0) return `${boot}${html}`;
  const at = index + '<head>'.length;
  return html.slice(0, at) + boot + html.slice(at);
}

/** Expand the shared style and brand mark, then add the theme boot script. */
export function shellPage(html: string, templates: PageTemplates, brand: Brand): string {
  return withThemeBoot(
    html.replaceAll('__SHELL_CSS__', templates.shellCss).replaceAll('__BRAND_MARK__', brandMark(brand)),
    templates,
    brand,
  );
}

export interface PageContext {
  templates: PageTemplates;
  brand: Brand;
  /** platformTitlebarBlock for shell pages, in the current chrome variant. */
  pageChrome: string;
  platformName: 'macos' | 'windows' | 'linux';
  serverBase: string;
  activeLocal: boolean;
  provisionMode: ProvisionMode;
  initModePrefill: ProvisionMode;
  cloudServerBase: string;
  localSupported: () => boolean;
}

const bool = (value: boolean): string => (value ? 'true' : 'false');

function framed(html: string, ctx: PageContext): string {
  return injectAfterBody(shellPage(html, ctx.templates, ctx.brand), ctx.pageChrome);
}

export function loginPage(ctx: PageContext): string {
  return framed(ctx.templates.login.replaceAll('HugAgentOS', ctx.brand.name), ctx);
}

/** The close-confirm window has native chrome: no titlebar block. */
export function closeConfirmPage(ctx: PageContext): string {
  return shellPage(ctx.templates.closeConfirm.replaceAll('HugAgentOS', ctx.brand.name), ctx.templates, ctx.brand);
}

export function serverConfigPage(ctx: PageContext): string {
  const html = ctx.templates.serverConfig
    .replaceAll('__CURRENT_BASE__', htmlEscape(ctx.serverBase))
    .replaceAll('HugAgentOS', ctx.brand.name);
  return framed(html, ctx);
}

export function setupPage(ctx: PageContext): string {
  const html = ctx.templates.setup
    .replaceAll('__CURRENT_BASE__', htmlEscape(ctx.serverBase))
    .replaceAll('__ACTIVE_LOCAL__', bool(ctx.activeLocal))
    .replaceAll('__HYBRID_DUAL__', bool(ctx.provisionMode === 'dual'))
    .replaceAll('__HYBRID_ONLY__', bool(ctx.brand.hybridOnly))
    .replaceAll('__LOCAL_SUPPORTED__', bool(ctx.localSupported()))
    .replaceAll('__PLATFORM__', ctx.platformName)
    .replaceAll('HugAgentOS', ctx.brand.name);
  return framed(html, ctx);
}

const MODE_VALUE: Record<ProvisionMode, string> = { local_only: 'local', cloud_only: 'cloud', dual: 'dual' };

export function initPage(ctx: PageContext): string {
  if (ctx.brand.hybridOnly) return fixedInitPage(ctx);
  // Prefer the remembered cloud base, else a non-local current base, else nothing.
  let cloudPrefill = '';
  if (ctx.cloudServerBase.trim() !== '') cloudPrefill = ctx.cloudServerBase;
  else if (!ctx.serverBase.includes('127.0.0.1')) cloudPrefill = ctx.serverBase;
  const html = ctx.templates.init
    .replaceAll('__CURRENT_MODE__', MODE_VALUE[ctx.initModePrefill])
    .replaceAll('__CLOUD_BASE__', htmlEscape(cloudPrefill.trim()))
    .replaceAll('__LOCAL_SUPPORTED__', bool(ctx.localSupported()))
    .replaceAll('__PLATFORM__', ctx.platformName)
    .replaceAll('HugAgentOS', ctx.brand.name);
  return framed(html, ctx);
}

export function fixedInitPage(ctx: PageContext): string {
  const html = ctx.templates.initFixed
    .replaceAll('__LOCAL_SUPPORTED__', bool(ctx.localSupported()))
    .replaceAll('__PLATFORM__', ctx.platformName)
    .replaceAll('__TAGLINE__', ctx.brand.tagline)
    .replaceAll('HugAgentOS', ctx.brand.name);
  return framed(html, ctx);
}

/** Every shell page, rendered once: only `localSupported()` varies after startup. */
export interface ShellPages {
  login: string;
  closeConfirm: string;
  serverConfig: string;
  setup(): string;
  init(): string;
}

/** Same bytes as calling the page functions per request, rendered at startup. */
export function renderShellPages(ctx: PageContext): ShellPages {
  const byLocalSupport = (render: (ctx: PageContext) => string): (() => string) => {
    const supported = render({ ...ctx, localSupported: () => true });
    const unsupported = render({ ...ctx, localSupported: () => false });
    return () => (ctx.localSupported() ? supported : unsupported);
  };
  return {
    login: loginPage(ctx),
    closeConfirm: closeConfirmPage(ctx),
    serverConfig: serverConfigPage(ctx),
    setup: byLocalSupport(setupPage),
    init: byLocalSupport(initPage),
  };
}
