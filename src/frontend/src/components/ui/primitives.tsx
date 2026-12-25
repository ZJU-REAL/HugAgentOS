import type { ButtonHTMLAttributes, CSSProperties, ReactNode, Ref } from 'react';
import { createPortal } from 'react-dom';
import { Button, Dropdown, Tooltip, type ButtonProps, type MenuProps } from 'antd';
import { ArrowLeft, Box, EllipsisVertical, File, FileArchive, FileImage, FileText, Hash, Presentation, Table2 } from 'lucide-react';
import { isMobileViewport } from '../../hooks/useIsMobileViewport';
import { usePortalHost } from '../../hooks/usePortalHost';
import { t } from '../../i18n';
import './tile.css';

const LOGOS = new Set(['alibabacloud', 'anthropic', 'azure', 'bedrock', 'deepseek', 'dingtalk', 'feishu', 'gemini', 'kimi', 'minimax',
  'ollama', 'openai', 'qwen', 'siliconcloud', 'wechat', 'wecom', 'zhipu']);
const MONO = new Set(['anthropic', 'minimax', 'ollama', 'openai']);

// 彩色标志里有近黑色的部分，深色下要反相再转回原色相
const INK = new Set(['kimi']);

export function BrandLogo({ name, size = 20 }: { name: string; size?: number }) {
  if (name === 'slack') return <Hash size={size} aria-hidden="true" />;
  if (!LOGOS.has(name)) return <Box size={size} aria-hidden="true" />;
  return <img className={`jx-brandLogo${MONO.has(name) ? ' is-mono' : INK.has(name) ? ' is-ink' : ''}`} src={`/home/logos/${name}.svg`} width={size} height={size} alt="" />;
}

const GLYPHS: Array<[RegExp, typeof File]> = [
  [/\.(xlsx?|csv|tsv)$/i, Table2],
  [/\.(pptx?|key)$/i, Presentation],
  [/\.(docx?|wps|txt|md|rtf|json|html?)$/i, FileText],
  [/\.(png|jpe?g|gif|webp|bmp|svg|avif|ico)$/i, FileImage],
  [/\.(zip|rar|7z|tar|gz|tgz)$/i, FileArchive],
];

export function FileGlyph({ name }: { name: string }) {
  const Glyph = GLYPHS.find(([pattern]) => pattern.test(name))?.[1] ?? File;
  return <Glyph aria-hidden="true" />;
}

interface IconButtonProps extends Omit<ButtonProps, 'type' | 'children'> { label: string; icon: ReactNode; active?: boolean; ref?: Ref<HTMLButtonElement | HTMLAnchorElement> }

export function IconButton({ label, icon, active, className = '', ...rest }: IconButtonProps) {
  return <Tooltip title={label}>
    <Button type="text" shape="circle" aria-label={label} aria-pressed={active} icon={icon}
      className={`jx-iconBtn${active ? ' is-on' : ''} ${className}`} {...rest} />
  </Tooltip>;
}

export function MoreMenu({ items, label = t('更多操作'), className = '' }: { items: MenuProps['items']; label?: string; className?: string }) {
  return <Dropdown trigger={['click']} placement="bottomRight" menu={{ items, onClick: ({ domEvent }) => domEvent.stopPropagation() }}>
    <Button type="text" shape="circle" className={`jx-iconBtn ${className}`} aria-label={label} icon={<EllipsisVertical />}
      onClick={event => event.stopPropagation()} />
  </Dropdown>;
}

interface FrameTopProps {
  title?: ReactNode;
  offset?: number;
  onBack?: () => void;
  mobileHeader?: boolean;
  children?: ReactNode;
}

export function FrameTop({ title, offset = 0, onBack, mobileHeader, children }: FrameTopProps) {
  const host = usePortalHost(() => {
    const top = isMobileViewport() ? null : document.querySelector('.jx-primaryPane > .jx-frameTop');
    return top || (mobileHeader ? document.querySelector('.jx-primaryPane .jx-mobileHeader') : null);
  }, mobileHeader);
  const content = <div className="jx-frameTools" style={host && offset ? { paddingLeft: `max(${offset - 12}px, var(--jx-desktop-titlebar-inset, 0px))` } : undefined}>
    {!host && onBack && <IconButton label={t('返回')} icon={<ArrowLeft />} onClick={onBack} />}
    {title && <span className="jx-frameTitle">{title}</span>}
    {children}
  </div>;
  return host ? createPortal(content, host) : content;
}

export function ListSkeleton({ rows = 6, boxed }: { rows?: number; boxed?: boolean }) {
  return <div className={`jx-listSkeleton${boxed ? ' jx-list--boxed' : ''}`} aria-hidden="true" aria-busy="true">
    {Array.from({ length: rows }, (_, index) => <div key={index}>
      <span className="jx-skeletonBlock" style={{ width: `${[52, 38, 62, 44, 30, 55][index % 6]}%` }} /><span className="jx-skeletonBlock" />
    </div>)}
  </div>;
}

export function Split({ list, children, width = 452 }: { list: ReactNode; children?: ReactNode; width?: number }) {
  return <div className={`jx-split${children ? ' has-detail' : ''}`} style={{ '--split-list': `${width}px` } as CSSProperties}>
    <div className="jx-splitList">{list}</div>
    {children && <div className="jx-splitDetail">{children}</div>}
  </div>;
}

export function TileGrid({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <div className={'jx-tileGrid ' + className}>{children}</div>;
}

interface TileProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'title'> {
  icon: ReactNode;
  title: string;
  description?: string;
  meta?: ReactNode;
  count?: number;
}

export function Tile({ icon, title, description, meta, count = 0, className = '', ...rest }: TileProps) {
  return <button type="button" className={'jx-tile ' + className} title={description || title} {...rest}>
    <span className="jx-tile-icon">{icon}{count > 0 && <b>{count > 99 ? '99+' : count}</b>}</span>
    <span className="jx-tile-body">
      <span className="jx-tile-title">{title}</span>
      {description && <span className="jx-tile-desc">{description}</span>}
      {meta && <span className="jx-tile-meta">{meta}</span>}
    </span>
  </button>;
}
