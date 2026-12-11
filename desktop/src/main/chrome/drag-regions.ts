// drag.js → -webkit-app-region. Electron has no startDragging(), so the drag surfaces and
// excluded controls listed in desktop/shared/chrome/drag.js become CSS. The
// /__desktop/win?action=drag sentinel drag.js still sends stays a no-op in main.
// Pure: no electron import.

/** Kept in sync with drag.js (SIDER_TOP / SURFACE / CONTROL); test/electron checks it. */
export const SIDER_TOP = ['.jx-sider>.ant-layout-sider-children', '.jx-classicModuleShell>.ant-layout-sider-children'];
export const SURFACES = ['#hugagent-titlebar', '#hugagent-mac-titlebar', '.jx-desktopTitlebar', '.jx-chatTopbar', '.jx-frameTop', '.jx-moduleSidebarHeader', ...SIDER_TOP];
export const CONTROLS = ['button', 'a', 'input', 'textarea', 'select', 'label', '[role=button]', '[role=tab]', '[role=menuitem]', '[contenteditable]', '.tb-drop', '.ant-segmented', '.ant-select'];

/**
 * drag.js only drags from the surface itself or its non-control descendants; inside the
 * sidebar only the strip the title bar leaves free (the sider-children element itself) drags.
 * Every control inside a surface is `no-drag`, otherwise app-region swallows its clicks.
 */
export function dragRegionCss(): string {
  const surfaces = SURFACES.join(',');
  const siderChildren = SIDER_TOP.map((s) => `${s}>*`).join(',');
  const controls = SURFACES.flatMap((surface) => CONTROLS.map((control) => `${surface} ${control}`)).join(',');
  return `${surfaces}{-webkit-app-region:drag}`
    + `${siderChildren}{-webkit-app-region:no-drag}`
    + `${controls}{-webkit-app-region:no-drag}`
    // Open title-bar menus overlap the SPA; they must stay clickable.
    + '#hugagent-titlebar .tb-menuGroup.open .tb-drop,#hugagent-titlebar .tb-drop *{-webkit-app-region:no-drag}';
}

/** drag.js returns early in the compact quick-ask window: no drag regions there either. */
export function wantsDragRegions(url: string): boolean {
  try {
    return new URL(url).searchParams.get('quickask') !== '1';
  } catch {
    return false;
  }
}
