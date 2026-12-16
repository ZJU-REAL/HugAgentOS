// Renders a shell page exactly as the desktop proxy serves it, using the shell's own page and title-bar
// code (src/main/proxy/pages.ts + chrome.ts) over desktop/shared. Used by scene-server.mjs.
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { resolveBrand } from '../../src/main/config/brand.ts';
import { menuFlags } from '../../src/main/menu/app-menu.ts';
import { loadChromeAssets, platformTitlebarBlock } from '../../src/main/proxy/chrome.ts';
import { closeConfirmPage, fixedInitPage, initPage, loadPageTemplates, loginPage, serverConfigPage, setupPage } from '../../src/main/proxy/pages.ts';

const shared = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'shared');
const MODE = { local: 'local_only', cloud: 'cloud_only', dual: 'dual' };

/**
 * @param {'login'|'init'|'init-fixed'|'setup'|'server-config'|'close-confirm'|'update-progress'} page
 * @param {{platform:'macos'|'windows'|'linux', serverBase?:string, cloudBase?:string, mode?:'local'|'cloud'|'dual',
 *   activeLocal?:boolean, dual?:boolean, localSupported?:boolean, brand?:object}} ctx
 */
export function renderShellPage(page, ctx) {
  if (page === 'update-progress') return readFileSync(join(shared, 'update-progress.html'), 'utf8');
  const brand = { ...resolveBrand({ appVersion: '1.0.5' }), ...(ctx.brand ?? {}) };
  const variant = ctx.platform === 'macos' ? 'mac' : 'windows';
  const pages = {
    templates: loadPageTemplates(shared),
    brand,
    pageChrome: platformTitlebarBlock(loadChromeAssets(shared), variant, false,
      menuFlags(brand.hybridOnly, ctx.dual ? 'dual' : MODE[ctx.mode ?? 'local'], brand.websiteUrl)),
    platformName: ctx.platform,
    serverBase: ctx.serverBase ?? '',
    activeLocal: Boolean(ctx.activeLocal),
    provisionMode: ctx.dual ? 'dual' : MODE[ctx.mode ?? 'local'],
    initModePrefill: MODE[ctx.mode ?? 'local'],
    cloudServerBase: ctx.cloudBase ?? '',
    localSupported: ctx.localSupported !== false,
  };
  switch (page) {
    case 'login': return loginPage(pages);
    case 'close-confirm': return closeConfirmPage(pages);
    case 'server-config': return serverConfigPage(pages);
    case 'setup': return setupPage(pages);
    case 'init': return initPage(pages);
    case 'init-fixed': return fixedInitPage(pages);
    default: throw new Error(`unknown page ${page}`);
  }
}
