import { useAutomationUnreadCount } from '../automation/useAutomationUnreadCount';

/** Unread counts shown on module entries, by module id, in every navigation layout. */
export function useModuleBadges(): Partial<Record<string, number>> {
  return { automation: useAutomationUnreadCount() };
}
