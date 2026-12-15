// Window drag regions: the title row of the shell chrome and of the SPA, minus its controls, as
// -webkit-app-region CSS. The OS handles the drag and the double click to zoom. Pure: no electron
// import.

const SIDER_TOP = ['.jx-sider>.ant-layout-sider-children', '.jx-classicModuleShell>.ant-layout-sider-children'];
const SURFACES = ['#hugagent-titlebar', '#hugagent-mac-titlebar', '.jx-desktopTitlebar', '.jx-chatTopbar', '.jx-frameTop', '.jx-moduleSidebarHeader', ...SIDER_TOP];
const CONTROLS = ['button', 'a', 'input', 'textarea', 'select', 'label', '[role=button]', '[role=tab]', '[role=menuitem]', '[contenteditable]', '.tb-drop', '.ant-segmented', '.ant-select'];

/**
 * A surface drags as a whole, except that inside the sidebar only the strip the title bar
 * leaves free (the sider-children element itself) does. Every control inside a surface is `no-drag`, otherwise app-region swallows its clicks.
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

/** The compact quick-ask window has a native title bar: no drag regions there. */
export function wantsDragRegions(url: string): boolean {
  try {
    return new URL(url).searchParams.get('quickask') !== '1';
  } catch {
    return false;
  }
}
