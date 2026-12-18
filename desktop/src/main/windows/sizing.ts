// Main window size from the primary monitor's work area. Pure: no electron import.

export interface MainWindowDimensions {
  width: number;
  height: number;
  minWidth: number;
  minHeight: number;
}

/** Window size for a screen of the given logical (DIP) size, so a high DPI never pushes it off the desktop. */
export function logicalWindowDimensions(logicalWidth: number, logicalHeight: number): MainWindowDimensions {
  const availableWidth = Math.max(logicalWidth - 32, 760);
  const availableHeight = Math.max(logicalHeight - 48, 520);
  const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi);
  const width = Math.min(clamp(logicalWidth * 0.92, 960, 1680), availableWidth);
  const height = Math.min(clamp(logicalHeight * 0.9, 640, 1080), availableHeight);
  return { width, height, minWidth: Math.min(width, 960), minHeight: Math.min(height, 640) };
}

/** The 1.0.5 rule as recorded (physical pixels and a scale factor floored at 1); test/parity checks it. */
export function adaptiveWindowDimensions(physicalWidth: number, physicalHeight: number, scaleFactor: number): MainWindowDimensions {
  const scale = Number.isFinite(scaleFactor) ? Math.max(scaleFactor, 1) : 1;
  return logicalWindowDimensions(physicalWidth / scale, physicalHeight / scale);
}

/** Main window size from the display's size, which Electron already gives in DIP. */
export function mainWindowDimensions(display: { size: { width: number; height: number } }): MainWindowDimensions {
  return logicalWindowDimensions(display.size.width, display.size.height);
}
