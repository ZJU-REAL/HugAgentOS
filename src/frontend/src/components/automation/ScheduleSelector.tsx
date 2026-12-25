import { useEffect, useState } from 'react';
import { DatePicker, Select, TimePicker } from 'antd';
import dayjs, { Dayjs } from 'dayjs';
import { t } from '../../i18n';
import { currentTimezone } from './automationLocation';
import { wallNow, type ScheduleValue } from './scheduleTime';

type FrequencyKey = 'hourly' | 'daily' | 'weekday' | 'weekly';

const FREQ_OPTIONS: { value: FrequencyKey; label: string }[] = [
  { value: 'hourly', label: t('每小时') }, { value: 'daily', label: t('每天') },
  { value: 'weekday', label: t('工作日') }, { value: 'weekly', label: t('每周') },
];
const WEEKDAY_OPTIONS = [
  { value: 1, label: t('周一') }, { value: 2, label: t('周二') }, { value: 3, label: t('周三') },
  { value: 4, label: t('周四') }, { value: 5, label: t('周五') }, { value: 6, label: t('周六') }, { value: 0, label: t('周日') },
];

const range = (start: number, end: number) => Array.from({ length: Math.max(0, end - start) }, (_, i) => start + i);
const buildOnceCron = (dt: Dayjs) => `${dt.minute()} ${dt.hour()} ${dt.date()} ${dt.month() + 1} *`;
const buildRecurringCron = (freq: FrequencyKey, h: number, m: number, w: number) => (
  freq === 'hourly' ? `${m} * * * *` : freq === 'weekday' ? `${m} ${h} * * 1-5` : freq === 'weekly' ? `${m} ${h} * * ${w}` : `${m} ${h} * * *`
);

function parseRecurringCron(cron: string): { freq: FrequencyKey; hour: number; minute: number; weekday: number } {
  const parts = cron.trim().split(/\s+/);
  if (parts.length !== 5) return { freq: 'daily', hour: 9, minute: 0, weekday: 1 };
  const [m, h, , , dow] = parts;
  const minute = /^\d+$/.test(m) ? parseInt(m, 10) : 0;
  const hour = /^\d+$/.test(h) ? parseInt(h, 10) : 9;
  if (h === '*' || h.startsWith('*/')) return { freq: 'hourly', hour: 0, minute, weekday: 1 };
  if (dow === '1-5') return { freq: 'weekday', hour, minute, weekday: 1 };
  if (/^\d$/.test(dow)) return { freq: 'weekly', hour, minute, weekday: parseInt(dow, 10) };
  return { freq: 'daily', hour, minute, weekday: 1 };
}

function parseOnceCron(cron: string, zone?: string): Dayjs {
  const parts = cron.trim().split(/\s+/);
  if (parts.length !== 5) return wallNow(zone).add(1, 'hour').startOf('minute');
  const [m, h, d, mo] = parts.map((p) => parseInt(p, 10));
  const now = wallNow(zone);
  const candidate = wallNow(zone).year(now.year()).month(mo - 1).date(d).hour(h).minute(m).second(0);
  return candidate.isBefore(now) ? candidate.add(1, 'year') : candidate;
}

export function ScheduleSelector({ value, onChange, timezone = currentTimezone() }: { value: ScheduleValue; onChange: (next: ScheduleValue) => void; timezone?: string }) {
  const [freq, setFreq] = useState<FrequencyKey>('daily');
  const [weekday, setWeekday] = useState(1);
  const [time, setTime] = useState<Dayjs>(dayjs('09:00', 'HH:mm'));
  const [onceAt, setOnceAt] = useState<Dayjs>(wallNow(timezone).add(1, 'hour').startOf('minute'));

  useEffect(() => {
    if (value.schedule_type === 'recurring') {
      const p = parseRecurringCron(value.cron_expression);
      setFreq(p.freq); setWeekday(p.weekday); setTime(dayjs().hour(p.hour).minute(p.minute).second(0));
    } else if (value.schedule_type === 'once') {
      setOnceAt(parseOnceCron(value.cron_expression, timezone));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value.schedule_type, timezone]);

  const emitRecurring = (nextFreq: FrequencyKey, at: Dayjs, day: number) =>
    onChange({ schedule_type: 'recurring', cron_expression: buildRecurringCron(nextFreq, at.hour(), at.minute(), day) });
  const choose = (kind: FrequencyKey | 'once' | 'manual') => {
    if (kind === 'once') onChange({ schedule_type: 'once', cron_expression: buildOnceCron(onceAt) });
    else if (kind === 'manual') onChange({ schedule_type: 'manual', cron_expression: '0 0 1 1 *' });
    else { setFreq(kind); emitRecurring(kind, time, weekday); }
  };
  const changeTime = (next: Dayjs | null) => { if (next) { setTime(next); emitRecurring(freq, next, weekday); } };
  const changeOnce = (next: Dayjs | null) => {
    if (next && !next.isBefore(wallNow(timezone))) { setOnceAt(next); onChange({ schedule_type: 'once', cron_expression: buildOnceCron(next) }); }
  };
  const recurring = value.schedule_type === 'recurring';

  return <div className="jx-schedule">
    <Select aria-label={t('调度方式')} value={recurring ? freq : (value.schedule_type as 'once' | 'manual')} popupMatchSelectWidth={false}
      onChange={choose} options={[...FREQ_OPTIONS, { value: 'once', label: t('单次执行') }, { value: 'manual', label: t('手动') }]} />
    {recurring && freq === 'weekly' && <Select aria-label={t('星期')} value={weekday} popupMatchSelectWidth={false} options={WEEKDAY_OPTIONS}
      onChange={(day) => { setWeekday(day); emitRecurring(freq, time, day); }} />}
    {recurring && freq === 'hourly' && <Select aria-label={t('起始分钟')} value={time.minute()} popupMatchSelectWidth={false}
      onChange={(minute) => changeTime(time.minute(minute))}
      options={range(0, 12).map((i) => ({ value: i * 5, label: t('第 {m} 分', { m: i * 5 }) }))} />}
    {recurring && freq !== 'hourly' && <TimePicker aria-label={t('时间')} value={time} onChange={changeTime} format="HH:mm" minuteStep={5} allowClear={false} />}
    {value.schedule_type === 'once' && <DatePicker aria-label={t('执行时间')} value={onceAt} onChange={changeOnce} showTime={{ format: 'HH:mm', minuteStep: 5 }}
      format="YYYY-MM-DD HH:mm" allowClear={false}
      disabledDate={(cur) => !!cur && cur.endOf('day').isBefore(wallNow(timezone))}
      disabledTime={(cur) => {
        const now = wallNow(timezone);
        return !cur || !cur.isSame(now, 'day') ? {} : { disabledHours: () => range(0, now.hour()), disabledMinutes: (h) => (h === now.hour() ? range(0, now.minute() + 1) : []) };
      }} />}
  </div>;
}
