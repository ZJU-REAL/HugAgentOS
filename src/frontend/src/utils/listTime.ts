import { t } from '../i18n';
import { formatDateKey, formatHourMinute, parseServerTime } from './date';

const WEEKDAYS = [t('周日'), t('周一'), t('周二'), t('周三'), t('周四'), t('周五'), t('周六')];

/** 距今几天（按应用时区的日历日）；没有时间时为 null */
export function daysAgo(value?: string | number | null): number | null {
  const key = formatDateKey(value);
  return key ? Math.round((Date.parse(formatDateKey(Date.now())) - Date.parse(key)) / 86_400_000) : null;
}

/** 昨天、周二、11-28、2025-11-28 */
function olderLabel(value: string | number, days: number): string {
  if (days === 1) return t('昨天');
  const key = formatDateKey(value);
  if (days > 1 && days < 7) return WEEKDAYS[new Date(key).getUTCDay()];
  return key.slice(0, 4) === formatDateKey(Date.now()).slice(0, 4) ? key.slice(5) : key;
}

/** 列表行尾的时间：刚刚、09:31、昨天、周二、11-28、2025-11-28 */
export function formatListTime(value?: string | number | null): string {
  const days = daysAgo(value);
  if (days === null) return '';
  if (Math.abs(Date.now() - parseServerTime(value)) < 60_000) return t('刚刚');
  return days <= 0 ? formatHourMinute(value) : olderLabel(value!, days);
}

/** 同上，但不写「刚刚」，将来的日子写日期。 */
export function formatDayLabel(value?: string | number | null, fallback = ''): string {
  const days = daysAgo(value);
  if (days === null) return fallback;
  return days === 0 ? formatHourMinute(value) : olderLabel(value!, days);
}
