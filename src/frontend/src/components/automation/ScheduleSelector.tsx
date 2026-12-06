import { wallNow, type ScheduleValue } from './scheduleTime';
/** 一行下拉框选执行时间。对外只给 schedule_type 和 cron，用户不用懂 cron。 */

import { DatePicker, Select, TimePicker } from 'antd';
import dayjs, { Dayjs } from 'dayjs';
import { useEffect, useState } from 'react';
import { t } from '../../i18n';
import { currentTimezone } from './automationLocation';

type FrequencyKey = 'hourly' | 'daily' | 'weekday' | 'weekly';

const FREQ_OPTIONS: { value: FrequencyKey; label: string }[] = [
  { value: 'hourly', label: t('每小时') },
  { value: 'daily', label: t('每天') },
  { value: 'weekday', label: t('工作日') },
  { value: 'weekly', label: t('每周') },
];

const WEEKDAY_OPTIONS: { value: number; label: string }[] = [
  { value: 1, label: t('周一') },
  { value: 2, label: t('周二') },
  { value: 3, label: t('周三') },
  { value: 4, label: t('周四') },
  { value: 5, label: t('周五') },
  { value: 6, label: t('周六') },
  { value: 0, label: t('周日') },
];

interface Props {
  value: ScheduleValue;
  onChange: (next: ScheduleValue) => void;
  timezone?: string;
}

// ─── Cron builders ─────────────────────────────────────────────

function buildRecurringCron(
  freq: FrequencyKey,
  hour: number,
  minute: number,
  weekday: number,
): string {
  switch (freq) {
    case 'hourly':
      return `${minute} * * * *`;
    case 'daily':
      return `${minute} ${hour} * * *`;
    case 'weekday':
      return `${minute} ${hour} * * 1-5`;
    case 'weekly':
      return `${minute} ${hour} * * ${weekday}`;
  }
}

function buildOnceCron(dt: Dayjs): string {
  // One-shot: pin minute/hour/day/month; weekday wildcard.
  return `${dt.minute()} ${dt.hour()} ${dt.date()} ${dt.month() + 1} *`;
}

/**
 * 单次执行的时间约束：已经过去的日期整天禁选，当天则把已过去的小时/分钟禁掉。
 * 选到过去的时间点没有任何意义——cron 要等到明年同一天才会再匹配一次，用户以为
 * 「马上执行」，实际是一年后。所以在选择器层面就挡掉，而不是等提交后报错。
 */
function disabledOnceDate(current: Dayjs, zone?: string): boolean {
  return !!current && current.endOf('day').isBefore(wallNow(zone));
}

function disabledOnceTime(current: Dayjs | null, zone?: string) {
  const now = wallNow(zone);
  if (!current || !current.isSame(now, 'day')) return {};
  return {
    disabledHours: () => range(0, now.hour()),
    disabledMinutes: (selectedHour: number) =>
      selectedHour === now.hour() ? range(0, now.minute() + 1) : [],
  };
}

function range(start: number, end: number): number[] {
  const out: number[] = [];
  for (let i = start; i < end; i += 1) out.push(i);
  return out;
}

// ─── Parse cron back into UI state (best-effort) ─────────────

function parseRecurringCron(cron: string): {
  freq: FrequencyKey;
  hour: number;
  minute: number;
  weekday: number;
} {
  const fallback = { freq: 'daily' as FrequencyKey, hour: 9, minute: 0, weekday: 1 };
  const parts = cron.trim().split(/\s+/);
  if (parts.length !== 5) return fallback;
  const [m, h, , , dow] = parts;
  const minute = /^\d+$/.test(m) ? parseInt(m, 10) : 0;
  const hour = /^\d+$/.test(h) ? parseInt(h, 10) : 9;

  // hourly: minute fixed, hour=*
  if (h === '*' || h.startsWith('*/')) {
    return { freq: 'hourly', hour: 0, minute, weekday: 1 };
  }
  if (dow === '1-5') {
    return { freq: 'weekday', hour, minute, weekday: 1 };
  }
  if (/^\d$/.test(dow)) {
    return { freq: 'weekly', hour, minute, weekday: parseInt(dow, 10) };
  }
  return { freq: 'daily', hour, minute, weekday: 1 };
}

function parseOnceCron(cron: string, zone?: string): Dayjs {
  const parts = cron.trim().split(/\s+/);
  if (parts.length !== 5) return wallNow(zone).add(1, 'hour').startOf('minute');
  const [m, h, d, mo] = parts.map((p) => parseInt(p, 10));
  const now = wallNow(zone);
  let year = now.year();
  // If the month/day has already passed this year, assume next year.
  const candidate = wallNow(zone).year(year).month(mo - 1).date(d).hour(h).minute(m).second(0);
  if (candidate.isBefore(now)) {
    year += 1;
  }
  return wallNow(zone).year(year).month(mo - 1).date(d).hour(h).minute(m).second(0);
}

// ─── Component ─────────────────────────────────────────────

export function ScheduleSelector({ value, onChange, timezone = currentTimezone() }: Props) {
  const [freq, setFreq] = useState<FrequencyKey>('daily');
  const [weekday, setWeekday] = useState<number>(1);
  const [time, setTime] = useState<Dayjs>(dayjs('09:00', 'HH:mm'));
  const [onceAt, setOnceAt] = useState<Dayjs>(wallNow(timezone).add(1, 'hour').startOf('minute'));

  // ── On mount (or when value changes from outside), hydrate local state from the current cron.
  useEffect(() => {
    if (value.schedule_type === 'recurring') {
      const parsed = parseRecurringCron(value.cron_expression);
      setFreq(parsed.freq);
      setWeekday(parsed.weekday);
      setTime(dayjs().hour(parsed.hour).minute(parsed.minute).second(0));
    } else if (value.schedule_type === 'once') {
      setOnceAt(parseOnceCron(value.cron_expression, timezone));
    }
    // manual: nothing to hydrate
    // Only re-run when the externally provided schedule_type/cron changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value.schedule_type, timezone]);

  const emit = onChange;

  const emitRecurring = (nextFreq: FrequencyKey, at: Dayjs, day: number) =>
    emit({ schedule_type: 'recurring', cron_expression: buildRecurringCron(nextFreq, at.hour(), at.minute(), day) });
  const choose = (kind: FrequencyKey | 'once' | 'manual') => {
    if (kind === 'once') emit({ schedule_type: 'once', cron_expression: buildOnceCron(onceAt) });
    // manual 不看 cron，但后端要求它有值
    else if (kind === 'manual') emit({ schedule_type: 'manual', cron_expression: '0 0 1 1 *' });
    else { setFreq(kind); emitRecurring(kind, time, weekday); }
  };
  const changeTime = (next: Dayjs | null) => {
    if (!next) return;
    setTime(next);
    emitRecurring(freq, next, weekday);
  };
  const changeOnce = (next: Dayjs | null) => {
    // 面板会禁用过去的时刻，手输的在这里再挡一次。
    if (!next || next.isBefore(wallNow(timezone))) return;
    setOnceAt(next);
    emit({ schedule_type: 'once', cron_expression: buildOnceCron(next) });
  };
  const recurring = value.schedule_type === 'recurring';

  return <div className="jx-schedule">
    <Select aria-label={t('调度方式')} value={recurring ? freq : value.schedule_type as 'once' | 'manual'} popupMatchSelectWidth={false}
      onChange={choose} options={[...FREQ_OPTIONS, { value: 'once', label: t('单次执行') }, { value: 'manual', label: t('手动') }]} />
    {recurring && freq === 'weekly' && <Select aria-label={t('星期')} value={weekday} popupMatchSelectWidth={false} options={WEEKDAY_OPTIONS}
      onChange={day => { setWeekday(day); emitRecurring(freq, time, day); }} />}
    {recurring && freq === 'hourly' && <Select aria-label={t('起始分钟')} value={time.minute()} popupMatchSelectWidth={false}
      onChange={minute => changeTime(time.minute(minute))}
      options={range(0, 12).map(index => ({ value: index * 5, label: t('第 {m} 分', { m: index * 5 }) }))} />}
    {recurring && freq !== 'hourly' && <TimePicker aria-label={t('时间')} value={time} onChange={changeTime} format="HH:mm" minuteStep={5} allowClear={false} />}
    {value.schedule_type === 'once' && <DatePicker aria-label={t('执行时间')} value={onceAt} onChange={changeOnce} showTime={{ format: 'HH:mm', minuteStep: 5 }}
      format="YYYY-MM-DD HH:mm" allowClear={false}
      disabledDate={current => disabledOnceDate(current, timezone)} disabledTime={current => disabledOnceTime(current, timezone)} />}
  </div>;
}
