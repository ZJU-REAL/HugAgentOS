import { Button, message } from 'antd';
import { Download } from 'lucide-react';
import { artifactOrigin, isArchiveMember, openLocalArtifact, type ArtifactLocation } from '../../../utils/artifactAccess';
import { t } from '../../../i18n';
import { IconButton } from '../../ui';
import { useFileDownload } from './useFileDownload';

interface FileActionButtonProps {
  file: ArtifactLocation & { name?: string };
  /** 28px icon for toolbars and rows; a labelled button otherwise. */
  icon?: boolean;
  onDownload?: () => void;
}

/** The one thing a file can always do: download it, or open it when it already lives on this computer. */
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
