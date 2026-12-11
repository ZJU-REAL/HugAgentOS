// Helpers the parity tests apply to the committed baselines (*.baseline.json).

export interface WindowSizing {
  scaleFloor: number;
  width: { ratio: number; min: number; max: number; margin: number; floor: number; minimumCap: number };
  height: { ratio: number; min: number; max: number; margin: number; floor: number; minimumCap: number };
  noMonitorFallback: { width: number; height: number; minWidth: number; minHeight: number };
  zoomSteps: number[];
}
export interface Dimensions { width: number; height: number; minWidth: number; minHeight: number }

/** The main window sizing rule recorded in windows.baseline.json, applied to one display. */
export function adaptiveWindowDimensions(sizing: WindowSizing, physicalWidth: number, physicalHeight: number, scaleFactor: number): Dimensions {
  const scale = Number.isFinite(scaleFactor) ? Math.max(scaleFactor, sizing.scaleFloor) : 1;
  const lw = physicalWidth / scale;
  const lh = physicalHeight / scale;
  const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi);
  const w = Math.min(clamp(lw * sizing.width.ratio, sizing.width.min, sizing.width.max), Math.max(lw - sizing.width.margin, sizing.width.floor));
  const h = Math.min(clamp(lh * sizing.height.ratio, sizing.height.min, sizing.height.max), Math.max(lh - sizing.height.margin, sizing.height.floor));
  return { width: w, height: h, minWidth: Math.min(w, sizing.width.minimumCap), minHeight: Math.min(h, sizing.height.minimumCap) };
}

/** `[key, text]` pairs of one language dictionary in desktop/shared/chrome/menu.js. */
export function menuDictionary(js: string, lang: string): [string, string][] {
  const start = js.search(new RegExp(`(^|[\\s,{])'?${lang.replace('-', '\\-')}'?\\s*:\\s*\\{`));
  if (start < 0) throw new Error(`menu.js: no ${lang} dictionary`);
  const open = js.indexOf('{', start + 1);
  let depth = 0;
  let end = open;
  for (; end < js.length; end++) {
    if (js[end] === '{') depth++;
    else if (js[end] === '}' && --depth === 0) break;
  }
  return [...js.slice(open + 1, end).matchAll(/([A-Za-z_]+)\s*:\s*'((?:[^'\\]|\\.)*)'/g)].map((m) => [m[1]!, m[2]!]);
}
