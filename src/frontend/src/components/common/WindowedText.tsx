import { useMemo, useState } from 'react';
import { findCitedHighlight } from '../../utils/highlight';
import { t } from '../../i18n';

const STEP = 2000;

export function WindowedText({ text, fragment, className, clamp = 500, before = 400, after = 900, onHitRef }: {
  text: string; fragment?: string; className?: string; clamp?: number; before?: number; after?: number;
  onHitRef?: (el: HTMLElement | null) => void;
}) {
  const range = useMemo(() => findCitedHighlight(text, fragment), [text, fragment]);
  const [full, setFull] = useState(false);
  const [extraBefore, setExtraBefore] = useState(0);
  const [extraAfter, setExtraAfter] = useState(0);
  const cls = className ? `jx-wt ${className}` : 'jx-wt';
  const chars = (n: number) => n.toLocaleString('zh-CN');

  if (!range) {
    if (full || text.length <= clamp) {
      return (
        <span className={cls}>
          {text}
          {text.length > clamp && <button type="button" className="jx-wt-btn" onClick={() => setFull(false)}>{t('收起')}</button>}
        </span>
      );
    }
    return (
      <span className={cls}>
        {text.slice(0, clamp)}<span className="jx-wt-ellipsis">…</span>
        <button type="button" className="jx-wt-btn" onClick={() => setFull(true)}>{t('展开全部 {n} 字', { n: chars(text.length) })}</button>
      </span>
    );
  }

  const start = full ? 0 : Math.max(0, range[0] - before - extraBefore);
  const end = full ? text.length : Math.min(text.length, range[1] + after + extraAfter);
  const restBefore = start, restAfter = text.length - end;
  return (
    <span className={cls}>
      {restBefore > 0 && <button type="button" className="jx-wt-btn jx-wt-btn--block" onClick={() => setExtraBefore(extraBefore + STEP)}>{t('展开上文（还有 {n} 字）', { n: chars(restBefore) })}</button>}
      {text.slice(start, range[0])}
      <mark className="jx-citedHit" ref={onHitRef as never} title={t('正文引用的就是这一段')}>{text.slice(range[0], range[1])}</mark>
      {text.slice(range[1], end)}
      {restAfter > 0 && <button type="button" className="jx-wt-btn jx-wt-btn--block" onClick={() => setExtraAfter(extraAfter + STEP)}>{t('展开下文（还有 {n} 字）', { n: chars(restAfter) })}</button>}
      {(restBefore > 0 || restAfter > 0) && <button type="button" className="jx-wt-btn jx-wt-btn--block" onClick={() => setFull(true)}>{t('显示全文')}</button>}
    </span>
  );
}

export default WindowedText;
