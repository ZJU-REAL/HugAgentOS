import type { ReactNode, Ref } from 'react';
import { createPortal } from 'react-dom';
import { Button, message, type ButtonProps } from 'antd';
import { Download, LoaderCircle } from 'lucide-react';
import { artifactOrigin, isArchiveMember, openLocalArtifact, type ArtifactLocation } from '../../../utils/artifactAccess';
import { t } from '../../../i18n';
import { IconButton } from '../../ui';
import { useFileDownload } from './useFileDownload';
import { useViewerHost } from './ViewerContext';
import './ViewerDock.css';
import './ViewerState.css';

interface FileActionButtonProps {
  file: ArtifactLocation & { name?: string };
  icon?: boolean;
  onDownload?: () => void;
}

export function FileActionButton({ file, icon = false, onDownload }: FileActionButtonProps) {
  const download = useFileDownload(file, onDownload);
  if (artifactOrigin(file) === 'local' && !isArchiveMember(file)) {
    return <Button size="small" onClick={() => {
      openLocalArtifact(file).catch(error => { message.error(error instanceof Error ? error.message : t('无法打开文件')); });
    }}>{t('用本机应用打开')}</Button>;
  }
  const label = t('下载 {name}', { name: file.name || t('文件') });
  return icon ? <IconButton label={label} icon={<Download />} {...download} />
    : <Button size="small" aria-label={label} {...download}>{t('下载')}</Button>;
}

export function ViewerDock({ children, slotRef, label = t('文件工具') }: { children?: ReactNode; slotRef?: Ref<HTMLDivElement>; label?: string }) {
  return <div className="jx-dock" role="toolbar" aria-label={label}>
    {slotRef && <div className="jx-dock-slot" ref={slotRef} />}
    {children}
  </div>;
}

export function DockGroup({ children, label }: { children: ReactNode; label?: string }) {
  return <div className="jx-dock-group" role={label ? 'group' : undefined} aria-label={label}>{children}</div>;
}

export function DockButton({ active, className = '', ...rest }: ButtonProps & { active?: boolean }) {
  return <Button type="text" size="small" aria-pressed={active} className={`jx-dock-text${active ? ' is-on' : ''} ${className}`} {...rest} />;
}

export function DockSlot({ children }: { children: ReactNode }) {
  const { dock } = useViewerHost();
  return dock ? createPortal(children, dock) : null;
}

export function ViewerLoading({ text = t('正在打开'), children }: { text?: string; children?: ReactNode }) {
  return <div className="jx-viewerState" role="status" aria-busy="true"><LoaderCircle className="jx-viewerState-spin" /><span>{text}</span>{children}</div>;
}

export function ViewerMessage({ text, reload = false, download = true, children }: { text: ReactNode; reload?: boolean; download?: boolean; children?: ReactNode }) {
  const host = useViewerHost();
  return <div className="jx-viewerState" role={reload ? 'alert' : undefined}>
    <span>{text}</span>
    <div className="jx-viewerState-actions">
      {reload && host.reload && <Button size="small" onClick={host.reload}>{t('重新加载')}</Button>}
      {children}
      {download && host.file && <FileActionButton file={host.file} />}
    </div>
  </div>;
}
