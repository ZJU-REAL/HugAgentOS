// Window parameters (main, dialogs, update progress), the single source the window factories
// read and test/parity compares with its recorded baseline. Pure.
// Per-platform values are { macos, windows, linux }; 'adaptive' sizes come from sizing.ts.
import { uiStrings } from '../strings/ui.ts';

export type PlatformName = 'macos' | 'windows' | 'linux';
type PerPlatform<T> = { macos?: T; windows?: T; linux?: T };

export interface WindowSpec {
  title: string;
  width: number | 'adaptive';
  height: number | 'adaptive';
  minWidth?: number | 'adaptive';
  minHeight?: number | 'adaptive';
  resizable: boolean;
  minimizable: boolean;
  maximizable: boolean;
  closable: boolean;
  alwaysOnTop: boolean;
  skipTaskbar: boolean;
  center: boolean;
  show: boolean;
  focused: boolean;
  decorations: boolean | PerPlatform<boolean>;
  titleBarStyle?: PerPlatform<'Overlay'>;
  hiddenTitle?: PerPlatform<boolean>;
  /** Title-bar inset; Electron's equivalent button origin is electronTrafficLights(). */
  trafficLightPosition?: PerPlatform<{ x: number; y: number }>;
  globalShortcut?: string;
}

export const windowSpecs = {
  main: {
    title: '{brand}',
    width: 'adaptive', height: 'adaptive', minWidth: 'adaptive', minHeight: 'adaptive',
    decorations: { macos: true, windows: false, linux: false },
    titleBarStyle: { macos: 'Overlay' },
    hiddenTitle: { macos: true },
    trafficLightPosition: { macos: { x: 18, y: 21 } },
    resizable: true, minimizable: true, maximizable: true, closable: true,
    alwaysOnTop: false, skipTaskbar: false, center: false, show: true, focused: true,
  },
  quickask: {
    title: uiStrings.quickAskTitle,
    width: 680, height: 540, minWidth: 480, minHeight: 360,
    alwaysOnTop: true, skipTaskbar: true, center: true, focused: true,
    resizable: true, minimizable: true, maximizable: true, closable: true, show: true, decorations: true,
    globalShortcut: 'Control+Shift+Space',
  },
  'close-confirm': {
    title: '{brand}',
    width: 460, height: 196,
    resizable: false, minimizable: false, maximizable: false, alwaysOnTop: true, skipTaskbar: true,
    center: true, show: false, focused: false, closable: true, decorations: true,
  },
  hug_updater_progress: {
    title: uiStrings.updateWindowTitle,
    width: 460, height: 168,
    resizable: false, minimizable: true, maximizable: false, closable: false, alwaysOnTop: false,
    skipTaskbar: false, center: true, show: true, focused: true, decorations: true,
  },
} as const satisfies Record<string, WindowSpec>;

export function specTitle(template: string, brand: string): string {
  return template.replace('{brand}', brand);
}

/**
 * The spec's traffic-light y is an inset that sizes the title-bar container (button height + y);
 * Electron's trafficLightPosition is the buttons' top-left. Same visual result: 14pt lights
 * centred in the 40pt title row → Electron y = 21 - 8 = 13 (verified by screenshot on macOS).
 */
export function electronTrafficLights(inset: { x: number; y: number }): { x: number; y: number } {
  return { x: inset.x, y: inset.y - 8 };
}

/** Fixed-size spec → BrowserWindow options (content size). */
export function fixedWindowOptions(spec: WindowSpec, brand: string) {
  return {
    title: specTitle(spec.title, brand),
    useContentSize: true,
    ...(typeof spec.width === 'number' ? { width: spec.width } : {}),
    ...(typeof spec.height === 'number' ? { height: spec.height } : {}),
    ...(typeof spec.minWidth === 'number' ? { minWidth: spec.minWidth } : {}),
    ...(typeof spec.minHeight === 'number' ? { minHeight: spec.minHeight } : {}),
    resizable: spec.resizable,
    minimizable: spec.minimizable,
    maximizable: spec.maximizable,
    closable: spec.closable,
    fullscreenable: spec.maximizable,
    alwaysOnTop: spec.alwaysOnTop,
    skipTaskbar: spec.skipTaskbar,
    center: spec.center,
    show: spec.show,
    autoHideMenuBar: true,
  };
}
