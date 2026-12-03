import { DeliveryFileIcon } from '../chat/DeliveryFileIcon';
import { t } from '../../i18n';
import { API_BASE } from '../../utils/apiBase';
import type { SharedFile } from './shareTypes';

// Only these open in the browser; the server downloads everything else anyway.
const OPENABLE = /^(image\/(png|jpeg|gif|webp)|application\/pdf)$/;

function sizeLabel(bytes?: number): string {
  if (!bytes || bytes < 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** Output files frozen into a share; a visitor downloads them with the link alone. */
export function SharedFiles({ shareId, files }: { shareId: string; files: SharedFile[] }) {
  if (!files.length) return null;
  return (
    <ul className="jx-shareFiles" aria-label={t('输出的文件')}>
      {files.map((file) => {
        const url = `${API_BASE}/v1/chat-shares/${encodeURIComponent(shareId)}/files/${encodeURIComponent(file.file_id)}`;
        const name = file.name.split(/[\\/]/).pop() || t('文件');
        return (
          <li key={file.file_id} className="jx-shareFile">
            <span className="jx-shareFileIcon"><DeliveryFileIcon name={name} /></span>
            <span className="jx-shareFileText">
              <span className="jx-shareFileName">{name}</span>
              {sizeLabel(file.size) && <span className="jx-shareFileSize">{sizeLabel(file.size)}</span>}
            </span>
            <span className="jx-shareFileLinks">
              {OPENABLE.test(file.mime_type || '') && (
                <a href={`${url}?inline=true`} target="_blank" rel="noopener noreferrer">{t('打开')}</a>
              )}
              <a href={url} download={name}>{t('下载')}</a>
            </span>
          </li>
        );
      })}
    </ul>
  );
}
