import type { ReactNode } from 'react';
import { Button } from 'antd';
import { LoaderCircle } from 'lucide-react';
import { t } from '../../../i18n';
import { FileActionButton } from './FileActionButton';
import { useViewerHost } from './ViewerContext';
import './ViewerState.css';

export function ViewerLoading({ text = t('正在打开'), children }: { text?: string; children?: ReactNode }) {
  return <div className="jx-viewerState" role="status" aria-busy="true"><LoaderCircle className="jx-viewerState-spin" /><span>{text}</span>{children}</div>;
}

/** One sentence plus the buttons that can solve it. Reloading and downloading come from the host. */
export function ViewerMessage({ text, reload = false, download = true, children }: {
  text: ReactNode;
  reload?: boolean;
  download?: boolean;
  children?: ReactNode;
}) {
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
