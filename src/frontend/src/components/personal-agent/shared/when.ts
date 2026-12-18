import { formatDateKey, formatHourMinute } from '../../../utils/date';
import { t } from '../../../i18n';
import { DAY } from '../../../constants/units';

/** A time as a list shows it: the hour today, yesterday or tomorrow by name, else the date. */
export function when(value?: string | number | null, withTime = false): string {
  if (!value) return '';
  const at = typeof value === 'number' && value < 1e12 ? value * 1000 : value;
  const key = formatDateKey(at);
  if (!key) return '';
  const time = formatHourMinute(at);
  const now = Date.now();
  if (key === formatDateKey(now)) return withTime ? t('今天 {time}', { time }) : time;
  const day = key === formatDateKey(now - DAY) ? t('昨天') : key === formatDateKey(now + DAY) ? t('明天')
    : key.slice(0, 4) === formatDateKey(now).slice(0, 4) ? key.slice(5) : key;
  return withTime ? day + ' ' + time : day;
}

/** How long something has been going on, in the largest unit that says enough. */
export function elapsed(since?: string | number | null, now = Date.now()): string {
  const start = typeof since === 'number' ? since * 1000 : Date.parse(since || '');
  const seconds = Math.max(0, Math.round((now - start) / 1000));
  if (!Number.isFinite(seconds)) return '';
  if (seconds < 60) return t('{n} 秒', { n: seconds });
  return seconds < 3600 ? t('{n} 分钟', { n: Math.floor(seconds / 60) }) : t('{n} 小时', { n: Math.floor(seconds / 3600) });
}
