import { useRef, useState, type PointerEvent as ReactPointerEvent, type WheelEvent as ReactWheelEvent } from 'react';
import { Modal } from 'antd';
import { CloseOutlined, ReloadOutlined, ZoomInOutlined, ZoomOutOutlined } from '@ant-design/icons';
import { t } from '../../i18n';
import { useUIStore } from '../../stores';

const MIN_SCALE = 0.2;
const MAX_SCALE = 8;
const STEP = 1.2;
const clampScale = (s: number) => Math.min(MAX_SCALE, Math.max(MIN_SCALE, s));
const isSvgSource = (name: string, url: string) => {
  const probe = `${name || ''} ${url || ''}`.toLowerCase();
  return /\.svg(\?|#|$)/.test(probe) || probe.includes('image/svg');
};

export default function ImagePreview() {
  const previewImage = useUIStore((s) => s.previewImage);
  const setPreviewImage = useUIStore((s) => s.setPreviewImage);
  const [scale, setScale] = useState(1);
  const [offset, setOffset] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const dragRef = useRef<{ px: number; py: number; ox: number; oy: number } | null>(null);

  const imageUrl = previewImage?.url;
  const [shownUrl, setShownUrl] = useState(imageUrl);
  if (imageUrl !== shownUrl) { setShownUrl(imageUrl); setScale(1); setOffset({ x: 0, y: 0 }); }

  const close = () => setPreviewImage(null);
  const reset = () => { setScale(1); setOffset({ x: 0, y: 0 }); };
  const zoomBy = (factor: number) => setScale((s) => { const next = clampScale(s * factor); if (next === 1) setOffset({ x: 0, y: 0 }); return next; });
  const onWheel = (e: ReactWheelEvent) => { e.preventDefault(); zoomBy(e.deltaY < 0 ? STEP : 1 / STEP); };
  const onPointerDown = (e: ReactPointerEvent) => {
    if (scale <= 1) return;
    e.preventDefault();
    (e.target as Element).setPointerCapture?.(e.pointerId);
    dragRef.current = { px: e.clientX, py: e.clientY, ox: offset.x, oy: offset.y };
    setDragging(true);
  };
  const onPointerMove = (e: ReactPointerEvent) => {
    if (dragRef.current) setOffset({ x: dragRef.current.ox + (e.clientX - dragRef.current.px), y: dragRef.current.oy + (e.clientY - dragRef.current.py) });
  };
  const endDrag = () => { dragRef.current = null; setDragging(false); };
  const isSvg = previewImage ? isSvgSource(previewImage.name, previewImage.url) : false;

  return (
    <Modal title={null} open={!!previewImage} onCancel={close} footer={null} width="auto" centered closable={false}
      mask={{ closable: true }} className="jx-imagePreviewModal" rootClassName="jx-imagePreviewRoot" destroyOnHidden>
      {previewImage && (
        <div className="jx-imagePreviewStage" onWheel={onWheel}>
          <div className="jx-imagePreviewCanvas" style={{ cursor: scale > 1 ? (dragging ? 'grabbing' : 'grab') : 'default' }}
            onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={endDrag} onPointerCancel={endDrag}
            onClick={(e) => { if (e.target === e.currentTarget) close(); }}>
            <img src={previewImage.url} alt={previewImage.name} draggable={false}
              className={`jx-imagePreviewImg${isSvg ? ' jx-imagePreviewImg--svg' : ''}${dragging ? ' dragging' : ''}`}
              style={{ transform: `translate(${offset.x}px, ${offset.y}px) scale(${scale})` }} />
          </div>
          <div className="jx-imagePreviewToolbar" onClick={(e) => e.stopPropagation()}>
            <button type="button" className="jx-imagePreviewTool" title={t('缩小')} onClick={() => zoomBy(1 / STEP)}><ZoomOutOutlined /></button>
            <span className="jx-imagePreviewZoomLabel">{Math.round(scale * 100)}%</span>
            <button type="button" className="jx-imagePreviewTool" title={t('放大')} onClick={() => zoomBy(STEP)}><ZoomInOutlined /></button>
            <button type="button" className="jx-imagePreviewTool" title={t('重置')} onClick={reset}><ReloadOutlined /></button>
            <button type="button" className="jx-imagePreviewTool" title={t('关闭')} onClick={close}><CloseOutlined /></button>
          </div>
        </div>
      )}
    </Modal>
  );
}
