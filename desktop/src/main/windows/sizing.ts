// Main window size from the primary monitor's work area. Pure: no electron import.

export interface MainWindowDimensions {
  width: number;
  height: number;
  minWidth: number;
  minHeight: number;
}

/** Fallback when no primary monitor is known. */
export const NO_MONITOR_DIMENSIONS: MainWindowDimensions = { width: 1440, height: 900, minWidth: 960, minHeight: 640 };

/**
 * Initial main window size from the monitor's logical resolution, so a remote
 * session's high DPI never pushes the window outside the usable desktop.
 */
export function adaptiveWindowDimensions(physicalWidth: number, physicalHeight: number, scaleFactor: number): MainWindowDimensions {
  const scale = Number.isFinite(scaleFactor) ? Math.max(scaleFactor, 1) : 1;
  const logicalWidth = physicalWidth / scale;
  const logicalHeight = physicalHeight / scale;
  const availableWidth = Math.max(logicalWidth - 32, 760);
  const availableHeight = Math.max(logicalHeight - 48, 520);
  const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi);
  const width = Math.min(clamp(logicalWidth * 0.92, 960, 1680), availableWidth);
  const height = Math.min(clamp(logicalHeight * 0.9, 640, 1080), availableHeight);
  return { width, height, minWidth: Math.min(width, 960), minHeight: Math.min(height, 640) };
}

/** Main window size from the display's physical pixel size and scale factor. */
export function mainWindowDimensions(display: { size: { width: number; height: number }; scaleFactor: number } | null): MainWindowDimensions {
  if (!display) return NO_MONITOR_DIMENSIONS;
  const { width, height } = display.size;
  const physicalWidth = Math.round(width * display.scaleFactor);
  const physicalHeight = Math.round(height * display.scaleFactor);
  return adaptiveWindowDimensions(physicalWidth, physicalHeight, display.scaleFactor);
}
