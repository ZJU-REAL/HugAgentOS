import { getLang } from '../i18n';
import type { I18nText } from './types';

/** Contributed text is a string or an i18n map: current locale → `zh-CN` → first available value. */
export function resolveText(value: I18nText | undefined, fallback = ''): string {
  if (typeof value === 'string') return value || fallback;
  if (!value || typeof value !== 'object') return fallback;
  return [value[getLang()], value['zh-CN'], ...Object.values(value)].find((text) => typeof text === 'string' && text) || fallback;
}

/** Fill `{input.field}`-style placeholders in a contributed step text. */
export function fillTemplate(text: string, vars: Record<string, unknown>): string {
  if (!text.includes('{')) return text;
  return text.replace(/\{([a-zA-Z0-9_.]{1,64})\}/g, (whole, path: string) => {
    const key = path.startsWith('input.') ? path.slice(6) : path;
    const value = vars[key];
    if (value === undefined || value === null) return whole;
    return typeof value === 'object' ? whole : String(value);
  });
}
