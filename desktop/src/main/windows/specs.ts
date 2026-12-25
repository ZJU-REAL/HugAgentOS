// Parameters of the fixed-size windows (quick ask, dialogs, update progress), the single source the window factories read. Pure.
import { uiStrings } from '../strings/ui.ts';

interface WindowSpec {
  title: string;
  width: number;
  height: number;
  minWidth?: number;
  minHeight?: number;
  resizable: boolean;
  minimizable: boolean;
  maximizable: boolean;
  closable: boolean;
  alwaysOnTop: boolean;
  skipTaskbar: boolean;
  center: boolean;
  show: boolean;
}

export const windowSpecs = {
  quickask: {
    title: uiStrings.quickAskTitle,
    width: 680, height: 540, minWidth: 480, minHeight: 360,
    alwaysOnTop: true, skipTaskbar: true, center: true,
    resizable: true, minimizable: true, maximizable: true, closable: true, show: true,
  },
  'close-confirm': {
    title: '{brand}',
    width: 460, height: 196,
    resizable: false, minimizable: false, maximizable: false, alwaysOnTop: true, skipTaskbar: true,
    center: true, show: false, closable: true,
  },
  hug_updater_progress: {
    title: uiStrings.updateWindowTitle,
    width: 460, height: 168,
    resizable: false, minimizable: true, maximizable: false, closable: false, alwaysOnTop: false,
    skipTaskbar: false, center: true, show: true,
  },
} as const satisfies Record<string, WindowSpec>;

/** Fixed-size spec → BrowserWindow options (content size). */
export function fixedWindowOptions(spec: WindowSpec, brand: string) {
  return {
    ...spec,
    title: spec.title.replace('{brand}', brand),
    useContentSize: true,
    fullscreenable: spec.maximizable,
    autoHideMenuBar: true,
  };
}
