// Main window size from the primary monitor's work area. Pure: no electron import.

interface MainWindowDimensions {
  width: number;
  height: number;
  minWidth: number;
  minHeight: number;
}

/** Main window size from the display's size in DIP, so a high DPI never pushes it off the desktop. */
export function mainWindowDimensions(display: { size: { width: number; height: number } }): MainWindowDimensions {
  const { width: logicalWidth, height: logicalHeight } = display.size;
  const availableWidth = Math.max(logicalWidth - 32, 760);
  const availableHeight = Math.max(logicalHeight - 48, 520);
  const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi);
  const width = Math.min(clamp(logicalWidth * 0.92, 960, 1680), availableWidth);
  const height = Math.min(clamp(logicalHeight * 0.9, 640, 1080), availableHeight);
  return { width, height, minWidth: Math.min(width, 960), minHeight: Math.min(height, 640) };
}
