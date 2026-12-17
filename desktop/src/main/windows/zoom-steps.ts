// Zoom ladder. Pure: no electron import.
import { DEFAULT_ZOOM } from '../constants.ts';

/** View → Zoom In / Out presets, same as mainstream browsers. */
export const ZOOM_STEPS = [0.5, 0.67, 0.75, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0] as const;
const ZOOM_MIN = ZOOM_STEPS[0];
const ZOOM_MAX = ZOOM_STEPS[ZOOM_STEPS.length - 1]!;

/** Unset or non-finite → actual size; otherwise clamp to the ladder's range. */
export function sanitizeZoom(value: number | null | undefined): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) return DEFAULT_ZOOM;
  return Math.min(Math.max(value, ZOOM_MIN), ZOOM_MAX);
}

/** Next step from `current`: delta > 0 zooms in, < 0 out; snaps off-ladder values first. */
export function steppedZoom(current: number, delta: number): number {
  let index = 0;
  let best = Infinity;
  ZOOM_STEPS.forEach((step, i) => {
    const distance = Math.abs(step - current);
    if (distance < best) { best = distance; index = i; }
  });
  const next = Math.min(Math.max(index + delta, 0), ZOOM_STEPS.length - 1);
  return ZOOM_STEPS[next]!;
}

/** Action id → delta. */
export function zoomDelta(action: string): number | null {
  if (action === 'zoom_in') return 1;
  if (action === 'zoom_out') return -1;
  if (action === 'zoom_reset') return 0;
  return null;
}
