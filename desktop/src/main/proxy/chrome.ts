// Window chrome injected into the SPA and shell pages.
// The assets are read from desktop/shared/chrome/ at runtime.
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { hiddenTitlebarActions, type MenuFlags } from '../menu/app-menu.ts';

export const OVERLAY_OFFSET =
  '.ant-message{top:calc(var(--hugagent-desktop-titlebar-height) + 8px)!important}.ant-notification-top,.ant-notification-topLeft,.ant-notification-topRight{top:calc(var(--hugagent-desktop-titlebar-height) + 24px)!important}';

/** Windows/Linux title bar row. */
const TITLEBAR_HEIGHT = 32;
/** macOS: the traffic-light row above shell pages, and the strip the SPA leaves for it. */
const MAC_TITLEBAR_HEIGHT = 40;
const MAC_SPA_TITLEBAR_HEIGHT = 28;

/** The title bar height variable, and the body padding that keeps content below it (0: the page lays out itself). */
function offsetCss(height: number, bodyPadding: number, extra = ''): string {
  return `:root{--hugagent-desktop-titlebar-height:${height}px}${extra}`
    + `body{box-sizing:border-box!important;padding-top:${bodyPadding}${bodyPadding === 0 ? '' : 'px'}!important}`;
}

export const TB_OFFSET_SPA = offsetCss(TITLEBAR_HEIGHT, 0);
export const TB_OFFSET_PAGE = offsetCss(TITLEBAR_HEIGHT, TITLEBAR_HEIGHT);
// An SPA that draws its own title row marks <html data-desktop-titlebar>.
export const MAC_OFFSET_SPA = offsetCss(MAC_SPA_TITLEBAR_HEIGHT, 0, ':root[data-desktop-titlebar]{--hugagent-desktop-titlebar-height:0px}');
export const MAC_OFFSET_PAGE = offsetCss(MAC_TITLEBAR_HEIGHT, MAC_TITLEBAR_HEIGHT);

export interface ChromeAssets {
  menuCss: string;
  menuHtml: string;
  controlsHtml: string;
  menuJs: string;
  macCss: string;
  macJs: string;
  workspaceCss: string;
}

export function loadChromeAssets(sharedDir: string): ChromeAssets {
  const read = (name: string): string => readFileSync(path.join(sharedDir, 'chrome', name), 'utf8');
  return {
    menuCss: read('menu.css'),
    menuHtml: read('menu.html'),
    controlsHtml: read('controls.html'),
    menuJs: read('menu.js'),
    macCss: read('mac.css'),
    macJs: read('mac.js'),
    workspaceCss: read('workspace.css'),
  };
}

/**
 * Windows/Linux title bar; `spa` selects the SPA offsets and workspace style, otherwise shell pages.
 * The entries the shell's menu flags hide are listed in `data-hide`; menu.js removes them.
 */
export function titlebarBlock(assets: ChromeAssets, spa: boolean, flags: MenuFlags): string {
  const hidden = hiddenTitlebarActions(flags);
  const offsetCss = spa ? TB_OFFSET_SPA : TB_OFFSET_PAGE;
  const css = `${assets.menuCss}${spa ? assets.workspaceCss : ''}`;
  return (
    `<style id="hugagent-titlebar-style">${css}${offsetCss}${OVERLAY_OFFSET}</style>` +
    `<header id="hugagent-titlebar" data-height="${TITLEBAR_HEIGHT}"${hidden.length ? ` data-hide="${hidden.join(' ')}"` : ''}>${assets.menuHtml}<div class="tb-spacer"></div>${assets.controlsHtml}</header>` +
    `<script>${assets.menuJs}</script>`
  );
}

/** macOS title bar; `spa` selects the SPA offsets and workspace style, otherwise shell pages. */
export function macTitlebarBlock(assets: ChromeAssets, spa: boolean): string {
  const offsetCss = spa ? MAC_OFFSET_SPA : MAC_OFFSET_PAGE;
  const css = `${assets.macCss}${spa ? assets.workspaceCss : ''}`;
  return (
    `<style id="hugagent-titlebar-style">${css}${offsetCss}${OVERLAY_OFFSET}</style>` +
    `<header id="hugagent-mac-titlebar" data-height="${MAC_TITLEBAR_HEIGHT}" aria-hidden="true"></header><script>${assets.macJs}</script>`
  );
}

/** Title bar block: `spa` selects the SPA offsets, otherwise shell pages. */
export function platformTitlebarBlock(
  assets: ChromeAssets,
  variant: 'mac' | 'windows',
  spa: boolean,
  flags: MenuFlags,
): string {
  if (variant === 'mac') return macTitlebarBlock(assets, spa);
  return titlebarBlock(assets, spa, flags);
}

/** Insert `block` right after the opening `<body ...>` tag; without one, prepend it. */
export function injectAfterBody(html: string, block: string): string {
  const position = html.indexOf('<body');
  if (position >= 0) {
    const closing = html.indexOf('>', position);
    if (closing >= 0) return html.slice(0, closing + 1) + block + html.slice(closing + 1);
  }
  return `${block}${html}`;
}
