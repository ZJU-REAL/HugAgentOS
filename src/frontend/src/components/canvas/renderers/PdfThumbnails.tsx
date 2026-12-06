import { useEffect, useRef } from 'react';
import { t } from '../../../i18n';
import type { PdfDocument } from './pdfjs';

const WIDTH = 128;

interface PdfThumbnailsProps {
  doc: PdfDocument;
  size: { width: number; height: number };
  current: number;
  total: number;
  onOpen: (page: number) => void;
}

export function PdfThumbnails({ doc, size, current, total, onOpen }: PdfThumbnailsProps) {
  return <nav className="jx-pdfThumbs" aria-label={t('页面')}>
    {Array.from({ length: total }, (_, index) => index + 1).map(page =>
      <Thumbnail key={page} doc={doc} page={page} height={WIDTH * size.height / size.width} active={page === current} onOpen={onOpen} />)}
  </nav>;
}

function Thumbnail({ doc, page, height, active, onOpen }: { doc: PdfDocument; page: number; height: number; active: boolean; onOpen: (page: number) => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (active) ref.current?.scrollIntoView({ block: 'nearest' }); }, [active]);
  useEffect(() => {
    const button = ref.current;
    if (!button) return;
    let cancelled = false;
    // Render once, when the thumbnail first comes near the visible part of the list.
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      observer.disconnect();
      void doc.getPage(page).then(async source => {
        const base = source.getViewport({ scale: 1 });
        const viewport = source.getViewport({ scale: WIDTH * Math.min(2, window.devicePixelRatio || 1) / base.width });
        const canvas = document.createElement('canvas');
        canvas.width = viewport.width;
        canvas.height = viewport.height;
        await source.render({ canvas, viewport }).promise;
        if (!cancelled) button.replaceChildren(canvas);
      }).catch(() => { /* an unreadable page keeps its blank frame */ });
    }, { rootMargin: '200px 0px' });
    observer.observe(button);
    return () => { cancelled = true; observer.disconnect(); };
  }, [doc, page]);
  return <div className="jx-pdfThumb"><span>{page}</span>
    <button ref={ref} type="button" className="jx-pdfThumb-page" aria-label={t('第 {n} 页', { n: page })} aria-current={active || undefined} style={{ width: WIDTH, height }} onClick={() => onOpen(page)} />
  </div>;
}
