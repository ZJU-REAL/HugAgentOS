import { t } from '../../i18n';
import { readNumber, readRecord, readRecords, readText } from '../pointer';
import { usableActions, type ViewProps } from '../ViewProps';
import { CiteTag, InlineActions, RawValue } from './shared';
import { BarList, DonutChart, formatNumber, RadarChart, SeriesChart, type Point } from './svg/primitives';

export function ComparisonView({ data, map }: ViewProps) {
  const rows = readRecords(data, map.items ?? map.subjects);
  if (rows.length === 0) return <div className="jx-pv-empty">{t('暂无对比数据')}</div>;

  const subjects = rows.map((row, index) => readText(row, map.subject) || t('主体 {n}', { n: index + 1 }));
  const metricSets = rows.map((row) => readRecord(row, map.metrics));
  const metricNames = Array.from(new Set(metricSets.flatMap((set) => Object.keys(set)))).slice(0, 24);

  if (metricNames.length === 0) return <div className="jx-pv-empty">{t('暂无可对比的指标')}</div>;

  const highlight = map.highlight === 'max' ? 'max' : map.highlight === 'min' ? 'min' : null;

  return (
    <div className="jx-pv-tableWrap">
      <table className="jx-pv-table jx-pv-comparison">
        <thead>
          <tr>
            <th>{t('指标')}</th>
            {subjects.map((subject) => <th key={subject}>{subject}</th>)}
          </tr>
        </thead>
        <tbody>
          {metricNames.map((metric) => {
            const values = metricSets.map((set) => readNumber(set, `$.${metric}`));
            const numeric = values.filter((v): v is number => v !== undefined);
            const best = highlight && numeric.length > 1
              ? (highlight === 'max' ? Math.max(...numeric) : Math.min(...numeric))
              : undefined;
            return (
              <tr key={metric}>
                <td className="jx-pv-comparisonMetric">{metric}</td>
                {metricSets.map((set, index) => {
                  const numericValue = values[index];
                  const raw = set[metric];
                  const text = numericValue !== undefined
                    ? formatNumber(numericValue)
                    : raw == null ? '—' : String(raw);
                  const isBest = best !== undefined && numericValue === best;
                  return (
                    <td key={`${metric}-${index}`} className={isBest ? 'jx-pv-best' : undefined}>
                      {text}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const DONUT_MAX_SLICES = 8;

export function DistributionView({ data, map }: ViewProps) {
  const rows = readRecords(data, map.items);
  const points: Point[] = rows
    .map((row, index) => ({
      label: readText(row, map.label) || t('第 {n} 项', { n: index + 1 }),
      value: readNumber(row, map.value) ?? 0,
    }))
    .filter((point) => point.value > 0);

  if (points.length === 0) return <div className="jx-pv-empty">{t('暂无分布数据')}</div>;

  const unit = typeof map.unit === 'string' ? map.unit : '';
  const useDonut = map.kind === 'donut' || (map.kind !== 'bar' && points.length <= DONUT_MAX_SLICES);

  return (
    <div className="jx-pv-analytic">
      {useDonut ? <DonutChart points={points} /> : <BarList points={points} unit={unit} />}
    </div>
  );
}

export function RankingView({ data, map, actions, ctx }: ViewProps) {
  const items = readRecords(data, map.items);
  if (items.length === 0) return <div className="jx-pv-empty">{t('暂无排名数据')}</div>;
  const itemActions = usableActions(actions, 'item', ctx.toolName);

  const scores = items.map((item) => readNumber(item, map.score) ?? 0);
  const maxScore = Math.max(...scores, 1);

  return (
    <ol className="jx-pv-ranking">
      {items.map((item, index) => {
        const rank = readNumber(item, map.rank) ?? index + 1;
        const name = readText(item, map.name) || t('第 {n} 名', { n: rank });
        const score = scores[index];
        const trend = readText(item, map.trend);
        const rising = /^\+|升|↑/.test(trend);
        const falling = /^-|降|↓/.test(trend);
        return (
          <li className="jx-pv-rankRow" key={`${name}-${index}`}>
            <span className={`jx-pv-rankNo${rank <= 3 ? ' top' : ''}`}>{rank}</span>
            <span className="jx-pv-rankName" title={name}>{name}</span>
            <span className="jx-pv-rankTrack">
              <span className="jx-pv-rankFill" style={{ width: `${Math.max(2, (score / maxScore) * 100)}%` }} />
            </span>
            {score > 0 && <span className="jx-pv-rankScore">{formatNumber(score)}</span>}
            {trend && (
              <span className={`jx-pv-rankTrend${rising ? ' up' : falling ? ' down' : ''}`}>{trend}</span>
            )}
            <InlineActions actions={itemActions} item={item} ctx={ctx} />
          </li>
        );
      })}
    </ol>
  );
}

const RADAR_MIN_AXES = 3;

export function ScoreView({ data, map }: ViewProps) {
  const rows = readRecords(data, map.items);
  const points: Point[] = rows
    .map((row, index) => ({
      label: readText(row, map.label) || t('维度 {n}', { n: index + 1 }),
      value: readNumber(row, map.value) ?? 0,
    }))
    .filter((point) => Number.isFinite(point.value));

  if (points.length === 0) return <div className="jx-pv-empty">{t('暂无评价数据')}</div>;

  const max = typeof map.max === 'number' ? map.max : undefined;

  return (
    <div className="jx-pv-analytic jx-pv-score">
      {points.length >= RADAR_MIN_AXES
        ? <RadarChart points={points} max={max} />
        : <BarList points={points} />}
    </div>
  );
}

function sentimentClass(value: string): string {
  if (/正|利好|positive/i.test(value)) return ' positive';
  if (/负|利空|风险|negative/i.test(value)) return ' negative';
  return '';
}

export function TimelineView({ data, map, ctx }: ViewProps) {
  const items = readRecords(data, map.items);
  if (items.length === 0) return <div className="jx-pv-empty">{t('暂无事件')}</div>;

  return (
    <ul className="jx-pv-timeline">
      {items.map((item, index) => {
        const time = readText(item, map.time);
        const title = readText(item, map.title) || t('事件 {n}', { n: index + 1 });
        const snippet = readText(item, map.snippet);
        const source = readText(item, map.source);
        const sentiment = readText(item, map.sentiment);
        return (
          <li className={`jx-pv-timelineItem${sentimentClass(sentiment)}`} key={index}>
            <span className="jx-pv-timelineDot" aria-hidden="true" />
            <div className="jx-pv-timelineBody">
              <div className="jx-pv-timelineHead">
                {time && <time className="jx-pv-timelineTime">{time}</time>}
                <button
                  type="button"
                  className="jx-pv-timelineTitle"
                  onClick={() => ctx.openDetail?.(title, <RawValue value={item} expanded />)}
                >
                  {title}
                </button>
                <CiteTag item={item} />
              </div>
              {snippet && <p className="jx-pv-timelineSnippet">{snippet}</p>}
              {(source || sentiment) && (
                <div className="jx-pv-timelineMeta">
                  {source && <span>{source}</span>}
                  {sentiment && <span className="jx-pv-timelineSentiment">{sentiment}</span>}
                </div>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

export function TimeseriesView({ data, map }: ViewProps) {
  const rows = readRecords(data, map.series ?? map.items);
  const points: Point[] = rows
    .map((row, index) => ({
      label: readText(row, map.x) || String(index + 1),
      value: readNumber(row, map.y) ?? 0,
    }))
    .filter((point) => Number.isFinite(point.value));

  if (points.length === 0) return <div className="jx-pv-empty">{t('暂无趋势数据')}</div>;

  const unit = typeof map.unit === 'string' ? map.unit : '';
  const kind = map.kind === 'bar' ? 'bar' : 'line';

  return (
    <div className="jx-pv-analytic">
      {unit && <div className="jx-pv-analyticUnit">{t('单位：{unit}', { unit })}</div>}
      <SeriesChart points={points} kind={kind} unit={unit} />
    </div>
  );
}
