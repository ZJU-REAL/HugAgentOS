import { useShallow } from 'zustand/react/shallow';
import { FilePreviewPane } from '../components/file/FilePreviewPane';
import { IconButton } from '../components/ui';
import { t } from '../i18n';
import { useCanvasStore } from '../stores/canvasStore';
import { X } from 'lucide-react';

/** 在对话旁边看文件；手机上盖住对话。 */
export function PublicFilePreview() {
  const { isOpen, activeView, artifact, closeCanvas } = useCanvasStore(useShallow(s => ({ isOpen: s.isOpen, activeView: s.activeView, artifact: s.artifact, closeCanvas: s.closeCanvas })));
  if (!isOpen || activeView !== 'file' || !artifact) return null;
  return <aside className="jx-publicFile" aria-label={artifact.name}>
    <header><span title={artifact.name}>{artifact.name}</span><IconButton label={t('关闭')} icon={<X />} onClick={closeCanvas} /></header>
    <FilePreviewPane item={{
      id: artifact.file_id, file_id: artifact.file_id, name: artifact.name,
      type: artifact.mime_type?.startsWith('image/') ? 'image' : 'document',
      download_url: artifact.url, mime_type: artifact.mime_type, size: artifact.size,
      chat_id: artifact.chat_id, origin: artifact.origin, created_at: '',
    }} />
  </aside>;
}
