import { useEffect, useRef, useState, type ChangeEvent, type PointerEvent } from 'react';
import { Button, Popover, Slider, message } from 'antd';
import { ZoomIn, ZoomOut } from 'lucide-react';
import { setMyAvatarUrl, uploadMyAvatar } from '../../api';
import { t } from '../../i18n';
import { useAuthStore } from '../../stores';
import { resolveAvatarUrl } from '../../utils/avatar';

const CROP_SIZE = 176;
const OUTPUT_SIZE = 256;
const MAX_FILE_BYTES = 8 * 1024 * 1024;
const DEFAULT_AVATARS = Array.from({ length: 8 }, (_, i) => `/icons/avatar/avatar-${i + 1}.png`);
const clamp = (value: number, limit: number) => Math.min(Math.max(value, -limit), limit);

/** 图片铺满圆形取景框所需的尺寸，以及最多能拖多远 */
function cropBox(image: { width: number; height: number }, zoom: number) {
  const scale = Math.max(CROP_SIZE / image.width, CROP_SIZE / image.height) * zoom;
  const width = image.width * scale, height = image.height * scale;
  return { scale, width, height, maxX: (width - CROP_SIZE) / 2, maxY: (height - CROP_SIZE) / 2 };
}

async function cropToBlob(source: string, box: ReturnType<typeof cropBox>, offset: { x: number; y: number }): Promise<Blob> {
  const image = new Image();
  image.src = source;
  await image.decode();
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = OUTPUT_SIZE;
  const side = CROP_SIZE / box.scale;
  canvas.getContext('2d')?.drawImage(image, (box.maxX - offset.x) / box.scale, (box.maxY - offset.y) / box.scale, side, side, 0, 0, OUTPUT_SIZE, OUTPUT_SIZE);
  const blob = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, 'image/png'));
  if (!blob) throw new Error(t('头像处理失败，请重试'));
  return blob;
}

function CropView({ source, saving, onSave, onCancel }: {
  source: string; saving: boolean; onSave: (blob: Blob) => void; onCancel: () => void;
}) {
  const [image, setImage] = useState<{ width: number; height: number }>();
  const [zoom, setZoom] = useState(1);
  const [offset, setOffset] = useState({ x: 0, y: 0 });
  const drag = useRef<{ x: number; y: number }>(undefined);
  const box = image && cropBox(image, zoom);
  const move = (x: number, y: number, limits = box) => { if (limits) setOffset({ x: clamp(x, limits.maxX), y: clamp(y, limits.maxY) }); };
  const start = (event: PointerEvent<HTMLDivElement>) => {
    drag.current = { x: event.clientX - offset.x, y: event.clientY - offset.y };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const stop = () => { drag.current = undefined; };
  return <>
    <div className="jx-avatarCrop" onPointerDown={start} onPointerUp={stop} onPointerCancel={stop}
      onPointerMove={event => { if (drag.current) move(event.clientX - drag.current.x, event.clientY - drag.current.y); }}>
      <img src={source} alt="" draggable={false} onLoad={event => setImage({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })}
        style={box && { width: box.width, height: box.height, transform: `translate(calc(-50% + ${offset.x}px), calc(-50% + ${offset.y}px))` }} />
      <span />
    </div>
    <div className="jx-avatarZoom"><ZoomOut />
      <Slider min={1} max={3} step={0.01} value={zoom} tooltip={{ open: false }} ariaLabelForHandle={t('缩放')}
        onChange={next => { setZoom(next); if (image) move(offset.x, offset.y, cropBox(image, next)); }} />
      <ZoomIn /></div>
    <div className="jx-setInline">
      <Button type="primary" size="small" loading={saving} disabled={!box} onClick={() => {
        if (box) void cropToBlob(source, box, offset).then(onSave, (error: Error) => message.error(error.message));
      }}>{t('保存')}</Button>
      <Button type="text" size="small" disabled={saving} onClick={onCancel}>{t('取消')}</Button>
    </div>
  </>;
}

/** 点头像换头像：选一个现成的，或上传图片后在原地裁剪。 */
export function AvatarPicker() {
  const { authUser, setAvatarUrl } = useAuthStore();
  const [open, setOpen] = useState(false);
  const [source, setSource] = useState<string>();
  const [problem, setProblem] = useState('');
  const [saving, setSaving] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const current = resolveAvatarUrl(authUser?.avatar_url);
  useEffect(() => () => { if (source) URL.revokeObjectURL(source); }, [source]);

  const pickFile = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    const wrong = !file.type.startsWith('image/') ? t('请上传图片文件') : file.size > MAX_FILE_BYTES ? t('图片不能超过 8 MB') : '';
    setProblem(wrong);
    if (!wrong) setSource(URL.createObjectURL(file));
  };
  const save = async (request: Promise<{ avatar_url: string | null }>) => {
    setSaving(true);
    try {
      setAvatarUrl((await request).avatar_url);
      setSource(undefined);
      setOpen(false);
    } catch (error) {
      message.error((error as Error).message || t('头像更新失败'));
    } finally {
      setSaving(false);
    }
  };

  const content = <div className="jx-avatarMenu">
    {source
      ? <CropView source={source} saving={saving} onSave={blob => void save(uploadMyAvatar(blob, 'avatar.png'))} onCancel={() => setSource(undefined)} />
      : <>
        <div className="jx-avatarGrid">
          {DEFAULT_AVATARS.map((url, index) => <Button key={url} type="text" shape="circle" disabled={saving} aria-pressed={current === url}
            aria-label={t('头像 {n}', { n: index + 1 })} className={current === url ? 'is-on' : ''} onClick={() => void save(setMyAvatarUrl(url))}>
            <img src={url} alt="" />
          </Button>)}
        </div>
        <div className="jx-setInline">
          {problem && <span className="jx-setError">{problem}</span>}
          <Button size="small" disabled={saving} onClick={() => fileInput.current?.click()}>{problem ? t('重新选择') : t('上传图片')}</Button>
        </div>
      </>}
  </div>;

  return <>
    <Popover open={open} onOpenChange={next => { if (!saving) { setOpen(next); if (!next) { setSource(undefined); setProblem(''); } } }}
      trigger="click" placement="bottomLeft" arrow={false} content={content}>
      <Button type="text" shape="circle" className="jx-profileAvatar" aria-label={t('更换头像')}><img src={current} alt="" /></Button>
    </Popover>
    <input ref={fileInput} type="file" accept="image/*" hidden onChange={pickFile} />
  </>;
}
