export type DesktopPlatform = 'macos' | 'windows';

/** The desktop shell's injected chrome marks <html> before the app script runs (desktop/shared/chrome),
 *  so this is fixed for the page. Linux uses the Windows chrome. The quick-ask window has no title row. */
export function desktopPlatform(): DesktopPlatform | null {
  if (typeof document === 'undefined' || new URLSearchParams(window.location.search).get('quickask') === '1') return null;
  const value = document.documentElement.dataset.desktopPlatform;
  return value === 'macos' || value === 'windows' ? value : null;
}
