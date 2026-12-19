import { useState } from 'react';
import { Button, Popover } from 'antd';
import { t } from '../../i18n';
import { useContextUsageView } from './useContextUsageView';
import { CONTEXT_CATEGORIES } from '../../constants/chat';

/** 上下文快用满了才出现：点开看被什么占了，一键压缩。平时在运行监控里看。 */
export function ContextGauge({ draftKey, onCompact }: { draftKey?: string; onCompact?: () => void } = {}) {
  const [open, setOpen] = useState(false);
  const view = useContextUsageView(draftKey);
  // Only a real window can say "almost full"; with no window there is nothing to warn about.
  if (!view || view.window === null || view.pct === null || view.level === 'ok') return null;
  const { breakdown, window, pct, note, modelName } = view;
  const rows = CONTEXT_CATEGORIES.map((item) => ({ ...item, value: breakdown[item.key] as number })).filter((row) => row.value > 0);
  return <Popover trigger="click" placement="topRight" arrow={false} open={open} onOpenChange={setOpen} content={
    <div className="jx-ctxPop">
      <div className="jx-ctxPop-head" title={[modelName, t(note)].filter(Boolean).join('\n')}>
        <strong>{t('已用 {pct}%', { pct })}</strong>
        <span>{breakdown.total.toLocaleString()} / {window.toLocaleString()}</span>
      </div>
      <div className="jx-ctxPop-bar" role="img" aria-label={t('上下文占用构成')}>
        {rows.map((row) => <span key={row.key} style={{ width: `${(row.value / Math.max(window, breakdown.total)) * 100}%` }} />)}
      </div>
      <dl>{rows.map((row) => <div key={row.key}>
        <dt>{t(row.label)}</dt><dd>{row.value.toLocaleString()}</dd><dd>{Math.round((row.value / window) * 100)}%</dd>
      </div>)}</dl>
      {onCompact && <Button type="primary" block onClick={() => { setOpen(false); onCompact(); }}>{t('压缩')}</Button>}
    </div>
  }>
    <button type="button" className="jx-composerChip jx-ctxGauge" data-level={view.level} aria-label={t('上下文占用 {pct}%', { pct })}>{pct}%</button>
  </Popover>;
}

export default ContextGauge;
