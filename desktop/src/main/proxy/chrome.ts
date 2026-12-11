// Window chrome injected into the SPA and shell pages.
// The assets are read from desktop/shared/chrome/ at runtime.
import { readFileSync } from 'node:fs';
import path from 'node:path';

export const OVERLAY_OFFSET =
  '.ant-message{top:calc(var(--hugagent-desktop-titlebar-height) + 8px)!important}.ant-notification-top,.ant-notification-topLeft,.ant-notification-topRight{top:calc(var(--hugagent-desktop-titlebar-height) + 24px)!important}';

const TITLEBAR_HEIGHT = 32;
export const TB_OFFSET_SPA =
  ':root{--hugagent-desktop-titlebar-height:32px}body{box-sizing:border-box!important;padding-top:0!important}';
export const TB_OFFSET_PAGE =
  ':root{--hugagent-desktop-titlebar-height:32px}body{box-sizing:border-box!important;padding-top:32px!important}';

const MAC_TITLEBAR_HEIGHT = 40;
export const MAC_OFFSET_SPA =
  ':root{--hugagent-desktop-titlebar-height:28px}:root[data-desktop-titlebar]{--hugagent-desktop-titlebar-height:0px}body{box-sizing:border-box!important;padding-top:0!important}';
export const MAC_OFFSET_PAGE =
  ':root{--hugagent-desktop-titlebar-height:40px}body{box-sizing:border-box!important;padding-top:40px!important}';

export interface ChromeAssets {
  menuCss: string;
  menuHtml: string;
  controlsHtml: string;
  menuJs: string;
  macCss: string;
  macJs: string;
  dragJs: string;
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
    dragJs: read('drag.js'),
    workspaceCss: read('workspace.css'),
  };
}

/** Hybrid-only builds have no other run mode, so the menu drops those entries. */
export function titlebarMenuFor(menuHtml: string, hybridOnly: boolean): string {
  if (!hybridOnly) return menuHtml;
  // Split into lines on \n, stripping one trailing \r; joining with \n drops a final newline.
  const lines = menuHtml.split('\n');
  if (lines.at(-1) === '') lines.pop();
  return lines
    .map((line) => (line.endsWith('\r') ? line.slice(0, -1) : line))
    .filter((line) => !['run_mode', 'server_config', 'local_server'].some((action) => line.includes(`data-act="${action}"`)))
    .join('\n');
}

/** Windows/Linux title bar; `spa` selects the SPA offsets and workspace style, otherwise shell pages. */
export function titlebarBlock(assets: ChromeAssets, spa: boolean, hybridOnly: boolean): string {
  const offsetCss = spa ? TB_OFFSET_SPA : TB_OFFSET_PAGE;
  const css = `${assets.menuCss}${spa ? assets.workspaceCss : ''}`;
  return (
    `<style id="hugagent-titlebar-style">${css}${offsetCss}${OVERLAY_OFFSET}</style>` +
    `<header id="hugagent-titlebar" data-height="${TITLEBAR_HEIGHT}">${titlebarMenuFor(assets.menuHtml, hybridOnly)}<div class="tb-spacer"></div>${assets.controlsHtml}</header>` +
    `<script>${assets.menuJs}${assets.dragJs}</script>`
  );
}

/** macOS title bar; `spa` selects the SPA offsets and workspace style, otherwise shell pages. */
export function macTitlebarBlock(assets: ChromeAssets, spa: boolean): string {
  const offsetCss = spa ? MAC_OFFSET_SPA : MAC_OFFSET_PAGE;
  const css = `${assets.macCss}${spa ? assets.workspaceCss : ''}`;
  return (
    `<style id="hugagent-titlebar-style">${css}${offsetCss}${OVERLAY_OFFSET}</style>` +
    `<header id="hugagent-mac-titlebar" data-height="${MAC_TITLEBAR_HEIGHT}" aria-hidden="true"></header><script>${assets.macJs}${assets.dragJs}</script>`
  );
}

/** Title bar block: `spa` selects the SPA offsets, otherwise shell pages. */
export function platformTitlebarBlock(
  assets: ChromeAssets,
  variant: 'mac' | 'windows',
  spa: boolean,
  hybridOnly: boolean,
): string {
  if (variant === 'mac') return macTitlebarBlock(assets, spa);
  return titlebarBlock(assets, spa, hybridOnly);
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
