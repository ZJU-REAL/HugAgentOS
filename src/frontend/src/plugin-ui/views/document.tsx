import { CircleCheck } from 'lucide-react';
import { t } from '../../i18n';
import { mdToHtml } from '../../utils/markdown';
import { resolveText } from '../i18n';
import { clip, readNumber, readRecord, readRecords, readText } from '../pointer';
import { usableActions, type ViewProps } from '../ViewProps';
import { CiteTag, InlineActions, RawValue } from './shared';
import { formatNumber } from './svg/primitives';

export function BadgeView({ data, map }: ViewProps) {
  const text = readText(data, map.text) || t('工具执行完成');
  return (
    <div className="jx-pv-badge">
      <CircleCheck className="jx-pv-badgeIcon" />
      <span>{text}</span>
    </div>
  );
}

function toPairs(data: unknown, map: Record<string, unknown>): Array<[string, unknown]> {
  const records = readRecords(data, map.rows);
  if (records.length > 0 && (records[0].key !== undefined || records[0].label !== undefined)) {
    return records.map((row) => [String(row.key ?? row.label ?? ''), row.value ?? row.val ?? '']);
  }
  return Object.entries(readRecord(data, map.rows));
}

export function KVView({ data, map }: ViewProps) {
  const pairs = toPairs(data, map).filter(([key]) => key);
  if (pairs.length === 0) return <div className="jx-pv-empty">{t('暂无数据')}</div>;
  return (
    <div className="jx-pv-kv">
      {pairs.map(([key, value]) => (
        <div className="jx-pv-kvRow" key={key}>
          <span className="jx-pv-kvKey">{key}</span>
          <div className="jx-pv-kvValue"><RawValue value={value} /></div>
        </div>
      ))}
    </div>
  );
}

export function ListView({ data, map, actions, ctx }: ViewProps) {
  const items = readRecords(data, map.items);
  if (items.length === 0) return <div className="jx-pv-empty">{t('暂无数据')}</div>;
  const itemActions = usableActions(actions, 'item', ctx.toolName);

  return (
    <div className="jx-pv-list">
      {items.map((item, index) => {
        const title = readText(item, map.title) || t('第 {n} 条', { n: index + 1 });
        const snippet = readText(item, map.snippet);
        const link = readText(item, map.link);
        const meta = (Array.isArray(map.meta) ? map.meta : [map.meta])
          .map((spec) => readText(item, spec))
          .filter(Boolean);
        return (
          <div className="jx-pv-listItem" key={index}>
            <div className="jx-pv-listHead">
              <span className="jx-pv-listIdx">{index + 1}</span>
              <button
                type="button"
                className="jx-pv-listTitle"
                onClick={() => ctx.openDetail?.(title, <RawValue value={item} expanded />)}
                title={t('点击查看详情')}
              >
                {title}
              </button>
              <CiteTag item={item} />
            </div>
            {snippet && <div className="jx-pv-listSnippet">{clip(snippet)}</div>}
            {(meta.length > 0 || link || itemActions.length > 0) && (
              <div className="jx-pv-listMeta">
                {meta.map((text) => <span key={text}>{text}</span>)}
                {link && <a href={link} target="_blank" rel="noopener noreferrer">{t('查看原文')}</a>}
                <InlineActions actions={itemActions} item={item} ctx={ctx} />
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export function MarkdownView({ data, map }: ViewProps) {
  const text = readText(data, map.text ?? '$');
  if (!text.trim()) return <div className="jx-pv-empty">{t('暂无内容')}</div>;
  return <div className="jx-md jx-pv-markdown" dangerouslySetInnerHTML={{ __html: mdToHtml(text) }} />;
}

export function MetricsView({ data, map }: ViewProps) {
  const items = readRecords(data, map.items);
  if (items.length === 0) return <div className="jx-pv-empty">{t('暂无指标')}</div>;
  const unit = typeof map.unit === 'string' ? map.unit : '';

  return (
    <div className="jx-pv-metrics">
      {items.map((item, index) => {
        const label = readText(item, map.label) || `#${index + 1}`;
        const numeric = readNumber(item, map.value);
        const value = numeric === undefined ? readText(item, map.value) || '—' : formatNumber(numeric);
        const delta = readText(item, map.delta);
        const rising = /^\+|增|上升|↑/.test(delta);
        const falling = /^-|降|下降|↓/.test(delta);
        return (
          <div className="jx-pv-metric" key={`${label}-${index}`}>
            <span className="jx-pv-metricLabel">{label}</span>
            <span className="jx-pv-metricValue">{value}{unit && <em>{unit}</em>}</span>
            {delta && (
              <span className={`jx-pv-metricDelta${rising ? ' up' : falling ? ' down' : ''}`}>{delta}</span>
            )}
          </div>
        );
      })}
    </div>
  );
}

function summarize(value: unknown): string {
  if (typeof value === 'string') return clip(value);
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (Array.isArray(value)) return t('{n} 条数据', { n: value.length });
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>;
    const named = record['名称'] ?? record.name ?? record['描述'] ?? record.description;
    if (typeof named === 'string' && named) return clip(named);
    return Object.keys(record).slice(0, 3).join('、');
  }
  return '';
}

export function SectionsView({ data, map, actions, ctx }: ViewProps) {
  const source = readRecord(data, map.sections);
  const excluded = new Set((Array.isArray(map.exclude) ? map.exclude : []).map(String));
  const entries = Object.entries(source).filter(([key]) => !excluded.has(key));
  const primary = usableActions(actions, 'primary', ctx.toolName);

  if (entries.length === 0 && primary.length === 0) {
    return <div className="jx-pv-empty">{t('暂无数据')}</div>;
  }

  return (
    <div className="jx-pv-sections">
      {primary.map((action) => (
        <button
          type="button"
          key={action.id}
          className="jx-pv-primaryAction"
          onClick={() => ctx.runAction?.(action, {})}
        >
          {resolveText(action.label, action.id)}
        </button>
      ))}
      <div className="jx-pv-sectionGrid">
        {entries.map(([key, value]) => (
          <button
            type="button"
            className="jx-pv-section"
            key={key}
            onClick={() => ctx.openDetail?.(key, <RawValue value={value} expanded />)}
            title={t('点击查看详情')}
          >
            <span className="jx-pv-sectionKey">{key}</span>
            <span className="jx-pv-sectionVal">{summarize(value)}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

const MAX_AUTO_COLUMNS = 12;

export function TableView({ data, map, ctx }: ViewProps) {
  const rows = readRecords(data, map.rows ?? map.items);
  if (rows.length === 0) return <div className="jx-pv-empty">{t('暂无数据')}</div>;

  const declared = Array.isArray(map.columns) ? (map.columns as unknown[]).map(String) : [];
  const columns = declared.length > 0 ? declared : Object.keys(rows[0]).slice(0, MAX_AUTO_COLUMNS);

  return (
    <div className="jx-pv-tableWrap">
      <table className="jx-pv-table">
        <thead>
          <tr>{columns.map((column) => <th key={column}>{column}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr
              key={index}
              onClick={() => ctx.openDetail?.(t('详情'), <RawValue value={row} expanded />)}
              title={t('点击查看详情')}
            >
              {columns.map((column) => {
                const value = row[column];
                const text = value == null
                  ? '—'
                  : typeof value === 'object'
                    ? t('{n} 项', { n: Object.keys(value as object).length })
                    : String(value);
                return <td key={column}>{text}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
