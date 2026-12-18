/** Whether the page is in front. Polling and watchers pause while it is hidden; outside a browser it counts as visible. */
export function pageVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState !== 'hidden';
}
