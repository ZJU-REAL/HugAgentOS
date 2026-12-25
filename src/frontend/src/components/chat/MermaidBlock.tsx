import { useEffect, useMemo, useState, type CSSProperties } from 'react';
import { ReloadOutlined, ZoomInOutlined, ZoomOutOutlined } from '@ant-design/icons';
import { t } from '../../i18n';

const MIN_ZOOM = 0.5;
const MAX_ZOOM = 2.5;
const ZOOM_STEP = 0.25;
const clampZoom = (v: number) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, v));

let mermaidLoading: Promise<typeof import('mermaid')> | null = null;
let idCounter = 0;

function getMermaid() {
  if (!mermaidLoading) {
    mermaidLoading = import('mermaid').then((m) => {
      m.default.initialize({
        startOnLoad: false,
        theme: 'default',
        securityLevel: 'loose',
        fontFamily: getComputedStyle(document.documentElement).fontFamily,
      });
      return m;
    });
  }
  return mermaidLoading;
}

export function MermaidBlock({ chart }: { chart: string }) {
  const [renderState, setRenderState] = useState<{ chart: string; svg?: string; error?: string } | null>(null);
  const [zoom, setZoom] = useState(1);
  const currentRender = renderState?.chart === chart ? renderState : null;
  const svgHtml = useMemo(
    () => (typeof currentRender?.svg === 'string' ? { __html: currentRender.svg } : null),
    [currentRender?.svg],
  );

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const mermaid = await getMermaid();
        if (cancelled) return;
        const { svg } = await mermaid.default.render(`jx-mermaid-${++idCounter}`, chart);
        if (!cancelled) setRenderState({ chart, svg });
      } catch (error: unknown) {
        if (!cancelled) setRenderState({ chart, error: error instanceof Error ? error.message : t('Mermaid 渲染失败') });
      }
    })();
    return () => { cancelled = true; };
  }, [chart]);

  if (currentRender?.error) {
    return (
      <div className="jx-mermaid jx-mermaid--error">
        <pre><code>{chart}</code></pre>
        <div className="jx-mermaid-errorMsg">{currentRender.error}</div>
      </div>
    );
  }
  if (!svgHtml) return <div className="jx-mermaid"><div className="jx-mermaid-loading">{t('加载图表中...')}</div></div>;

  return (
    <div className="jx-mermaid jx-mermaid--rendered">
      <div className="jx-mermaid-toolbar">
        <button type="button" className="jx-mermaid-zoomButton" title={t('缩小')} aria-label={t('缩小')} disabled={zoom <= MIN_ZOOM} onClick={() => setZoom((v) => clampZoom(v - ZOOM_STEP))}><ZoomOutOutlined /></button>
        <span className="jx-mermaid-zoomValue" aria-live="polite">{Math.round(zoom * 100)}%</span>
        <button type="button" className="jx-mermaid-zoomButton" title={t('放大')} aria-label={t('放大')} disabled={zoom >= MAX_ZOOM} onClick={() => setZoom((v) => clampZoom(v + ZOOM_STEP))}><ZoomInOutlined /></button>
        <button type="button" className="jx-mermaid-zoomButton" title={t('重置')} aria-label={t('重置')} disabled={zoom === 1} onClick={() => setZoom(1)}><ReloadOutlined /></button>
      </div>
      <div className="jx-mermaid-viewport">
        <div className="jx-mermaid-svgHost" style={{ '--jx-mermaid-width': `${zoom * 100}%` } as CSSProperties} dangerouslySetInnerHTML={svgHtml} />
      </div>
    </div>
  );
}

export function extractMermaidCharts(container: HTMLElement): Array<{ element: HTMLElement; chart: string }> {
  const results: Array<{ element: HTMLElement; chart: string }> = [];
  container.querySelectorAll<HTMLElement>('.jx-mermaid[data-chart]').forEach((el) => {
    const encoded = el.getAttribute('data-chart');
    if (!encoded) return;
    try { results.push({ element: el, chart: decodeURIComponent(atob(encoded)) }); } catch { /* ignore */ }
  });
  return results;
}
