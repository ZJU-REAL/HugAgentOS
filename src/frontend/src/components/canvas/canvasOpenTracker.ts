import { useCanvasStore } from '../../stores/canvasStore';

/** When the canvas last went from closed to open (ms). */
let openedAt = useCanvasStore.getState().isOpen ? 0 : -Infinity;
useCanvasStore.subscribe((state, previous) => {
  if (state.isOpen && !previous.isOpen) openedAt = Date.now();
});

/**
 * Whether the canvas itself is opening right now. Content inside a tab then rides the panel's
 * own open animation instead of playing a second one of its own.
 */
export function canvasOpenedRecently(windowMs = 120): boolean {
  return Date.now() - openedAt < windowMs;
}
