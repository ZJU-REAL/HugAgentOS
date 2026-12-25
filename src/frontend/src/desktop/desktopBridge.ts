export function desktopMenuActionUrl(action: string): string {
  return `/__desktop/menu?action=${encodeURIComponent(action)}`;
}

