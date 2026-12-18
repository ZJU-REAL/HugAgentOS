import { Button, Dropdown, message } from 'antd';
import { ChevronDown, Download, FolderOpen } from 'lucide-react';
import { useCanvasStore, type CanvasArtifact } from '../../stores/canvasStore';
import { artifactOrigin, openLocalArtifact } from '../../utils/artifactAccess';
import { t } from '../../i18n';
import { FileGlyph, IconButton, Row } from '../ui';
import { FileActionButton } from './viewer';

/** A file sent with a message: click to view it, hover to download or open it. */
export default function FileAttachmentCard({ name, downloadHref, artifact }: {
  name: string;
  downloadHref?: string;
  artifact?: CanvasArtifact;
}) {
  const openCanvas = useCanvasStore((s) => s.openCanvas);
  const local = !!artifact && artifactOrigin(artifact) === 'local';
  const openLocal = (folder: boolean) => {
    openLocalArtifact(artifact!, folder).catch((error) => { message.error(error instanceof Error ? error.message : t('无法打开文件')); });
  };
  const actions = local ? <>
    <Button size="small" onClick={() => openLocal(false)}>{t('打开')}</Button>
    <Dropdown trigger={['click']} menu={{ items: [{ key: 'folder', icon: <FolderOpen />, label: t('打开所在文件夹'), onClick: () => openLocal(true) }] }}>
      <IconButton label={t('打开选项')} icon={<ChevronDown />} />
    </Dropdown>
  </> : artifact ? <FileActionButton icon file={artifact} />
    : downloadHref && <IconButton label={t('下载 {name}', { name })} icon={<Download />} href={downloadHref} download={name} />;
  const ext = /\.([a-z0-9]{1,8})$/i.exec(name)?.[1]?.toUpperCase();
  const title = <span className="jx-sentFile-text">
    <span className="jx-sentFile-name" title={name}>{name}</span>
    <span className="jx-sentFile-meta">{ext ?? t('文件')}</span>
  </span>;
  return <Row className="jx-sentFile" title={title}
    icon={<span className="jx-sentFile-tile"><FileGlyph name={name} /></span>} actions={actions}
    onClick={artifact ? () => openCanvas(artifact) : undefined} />;
}
