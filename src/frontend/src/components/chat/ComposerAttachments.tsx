import { FileImage, FileSpreadsheet, FileText, X } from 'lucide-react';
import { useComposerFiles } from '../../hooks/useComposerFiles';
import { useComposerDraft } from '../../stores/composerStore';
import { useCanvasStore, type CanvasArtifact } from '../../stores/canvasStore';
import { getApiUrl } from '../../api';
import { t } from '../../i18n';
import { Spinner } from './ComposerStrip';

// 每个 File 一个稳定的 key：用数组下标的话，删掉中间一个会让后面的全部重新挂载。
let fileKeySeq = 0;
const fileKeyMap = new WeakMap<File, number>();
function getFileKey(file: File): string {
  let id = fileKeyMap.get(file);
  if (id === undefined) {
    id = ++fileKeySeq;
    fileKeyMap.set(file, id);
  }
  return `upload-${id}`;
}

function fileIcon(name: string) {
  if (/\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(name)) return <FileImage />;
  if (/\.(xlsx?|csv)$/i.test(name)) return <FileSpreadsheet />;
  return <FileText />;
}

function AttachmentChip({ name, loading, error, artifact, onRetry, onRemove }: {
  name: string; loading?: boolean; error?: string; artifact?: CanvasArtifact; onRetry?: () => void; onRemove: () => void;
}) {
  const openCanvas = useCanvasStore((s) => s.openCanvas);
  return <span className="jx-attachChip" aria-busy={loading || undefined}>
    {fileIcon(name)}
    {artifact && !loading && !error
      ? <button type="button" className="jx-attachChip-name" title={name} aria-label={`${t('预览')} ${name}`} onClick={() => openCanvas(artifact)}>{name}</button>
      : <span className="jx-attachChip-name" title={name}>{name}</span>}
    {loading && <Spinner />}
    {error && <span className="jx-attachChip-error" role="status" title={error}>{error}</span>}
    {error && onRetry && <button type="button" className="jx-attachChip-retry" aria-label={t('重试上传 {name}', { name })} onClick={onRetry}>{t('重试')}</button>}
    <button type="button" className="jx-attachChip-remove" aria-label={t('移除文件 {name}', { name })} title={t('移除')} onClick={onRemove}><X /></button>
  </span>;
}

export function ComposerAttachments({ currentChatId, removeFile, draftKey }: {
  currentChatId: string;
  draftKey: string;
  removeFile: (index: number) => void;
}) {
  const { uploadedFiles, uploadedArtifacts, uploadingFiles, uploadErrors, importedSpaceFiles, removeImportedSpaceFile } = useComposerDraft(draftKey);
  const { retryFile } = useComposerFiles(getApiUrl());
  if (uploadedFiles.length === 0 && importedSpaceFiles.length === 0) return null;
  const seen = new Map<string, number>();
  return <div className="jx-inputAttachments">
    {uploadedFiles.map((file, index) => {
      const uploaded = uploadedArtifacts.get(file);
      return <AttachmentChip key={getFileKey(file)} name={file.name} loading={uploadingFiles.has(file)}
        error={uploadErrors.get(file)} onRetry={() => retryFile(file, draftKey)} onRemove={() => removeFile(index)}
        artifact={uploaded ? {
          file_id: uploaded.file_id, origin: uploaded.origin, url: uploaded.download_url || `/files/${uploaded.file_id}`,
          name: file.name, mime_type: file.type, size: file.size, chat_id: currentChatId,
        } : undefined} />;
    })}
    {importedSpaceFiles.map((file, index) => {
      // 同一个文件可以引用多次，按出现次数编号保证 key 唯一。
      const nth = (seen.get(file.file_id) ?? 0) + 1;
      seen.set(file.file_id, nth);
      return <AttachmentChip key={`space-${file.file_id}-${nth}`} name={file.name} onRemove={() => removeImportedSpaceFile(index)}
        artifact={{
          file_id: file.file_id, origin: file.origin, url: file.download_url || `/files/${file.file_id}`,
          name: file.name, mime_type: file.mime_type, chat_id: currentChatId,
        }} />;
    })}
  </div>;
}
