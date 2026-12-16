// Paint rate of the hidden offscreen pages (browser-pages.ts). Pure: no electron import.
//
// Where frames are copied into the main process (Windows/Linux), every painted frame costs a full
// bitmap copy that nothing reads unless a client runs a CDP screencast, so idle pages paint at
// 30 fps. The offscreen frame rate also paces requestAnimationFrame, which Playwright's
// actionability checks wait on (an element is stable after two frames with the same box): at
// 30 fps that wait is about 33 ms longer per action, not noticeable next to the action itself.
// A screencast is what the user watches, so it gets 60 fps until it stops. Frames kept on the GPU
// (macOS) are never copied and keep Electron's default.

export const IDLE_FRAME_RATE = 30;
export const SCREENCAST_FRAME_RATE = 60;

/** The frame rate a page should paint at. */
export function offscreenFrameRate(framesOnGpu: boolean, screencasting: boolean): number {
  return framesOnGpu || screencasting ? SCREENCAST_FRAME_RATE : IDLE_FRAME_RATE;
}

/**
 * Whether the page is screencasting after a successful command on its own target (not a child
 * frame session): a start (also a restart with new options) turns it on, a stop turns it off.
 */
export function screencastingAfter(method: string, screencasting: boolean): boolean {
  if (method === 'Page.startScreencast') return true;
  if (method === 'Page.stopScreencast') return false;
  return screencasting;
}
