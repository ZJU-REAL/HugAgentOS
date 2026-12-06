import { DownloadOutlined } from '@ant-design/icons';
import type { ArtifactLocation } from '../../utils/artifactAccess';
import { t } from '../../i18n';
import { useFileDownload } from './viewer/useFileDownload';
import './ArtifactFileAction.css';

/** Labelled download on delivered file cards. */
export function ArtifactFileAction({ file, className }: { file: ArtifactLocation & { name?: string }; className?: string }) {
  const download = useFileDownload(file);
  return <a className={`jx-artifactAction ${className || ''}`} title={t('下载')} aria-label={t('下载 {name}', { name: file.name || t('文件') })} {...download}>
    <DownloadOutlined /> {t('下载')}
  </a>;
}
