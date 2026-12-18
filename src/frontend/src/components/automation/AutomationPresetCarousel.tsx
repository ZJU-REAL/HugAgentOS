import { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, Clock } from 'lucide-react';
import { t } from '../../i18n';
import { type AutomationPreset } from './automationPresets';
import { cronToHumanReadable } from './automationUtils';
import { AUTOMATION_PRESETS } from '../../constants/automation';

/** 推荐任务：横向卡片轮播，点卡片把示例预填进新建任务弹窗。 */
export function AutomationPresetCarousel({ onPick }: { onPick: (preset: AutomationPreset) => void }) {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const frameRef = useRef<number | null>(null);
  const [edges, setEdges] = useState({ atStart: true, atEnd: false });

  // 平滑滚动时 scroll 事件按帧连发，合并到一帧里量一次，翻到头才更新箭头
  const syncEdges = useCallback(() => {
    if (frameRef.current !== null) return;
    frameRef.current = window.requestAnimationFrame(() => {
      frameRef.current = null;
      const el = trackRef.current;
      if (!el) return;
      const next = { atStart: el.scrollLeft <= 1, atEnd: el.scrollLeft + el.clientWidth >= el.scrollWidth - 1 };
      setEdges(prev => prev.atStart === next.atStart && prev.atEnd === next.atEnd ? prev : next);
    });
  }, []);
  useEffect(() => {
    syncEdges();
    window.addEventListener('resize', syncEdges);
    return () => {
      window.removeEventListener('resize', syncEdges);
      if (frameRef.current !== null) window.cancelAnimationFrame(frameRef.current);
    };
  }, [syncEdges]);
  const page = (dir: -1 | 1) => {
    const el = trackRef.current;
    if (el) el.scrollBy({ left: dir * Math.max(el.clientWidth - 80, 240), behavior: 'smooth' });
  };

  return <section className="jx-taskPresets" aria-label={t('推荐任务')}>
    <div className="jx-taskPresets-head">
      <div className="jx-taskPresets-title">{t('推荐任务')}</div>
      <div className="jx-taskPresets-nav">
        <button type="button" className="jx-taskPresets-arrow" aria-label={t('上一组')} disabled={edges.atStart} onClick={() => page(-1)}><ChevronLeft /></button>
        <button type="button" className="jx-taskPresets-arrow" aria-label={t('下一组')} disabled={edges.atEnd} onClick={() => page(1)}><ChevronRight /></button>
      </div>
    </div>
    <div className="jx-taskPresets-track" ref={trackRef} onScroll={syncEdges} data-at-end={edges.atEnd ? 'true' : 'false'}>
      {AUTOMATION_PRESETS.map(preset => <button type="button" key={preset.id} className="jx-taskPresets-card" onClick={() => onPick(preset)}>
        <span className="jx-taskPresets-cardTitle">{preset.title}</span>
        <span className="jx-taskPresets-cardDesc">{preset.prompt}</span>
        <span className="jx-taskPresets-cardCron"><Clock />{cronToHumanReadable(preset.cron)}</span>
      </button>)}
    </div>
  </section>;
}
