import { useCallback, useRef, useState } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { Button, Dropdown, Tooltip, message } from 'antd';
import { FileUp, FolderUp, LoaderCircle, Plus } from 'lucide-react';
import { useFileDropZone } from '../../hooks/useFileDropZone';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { useProjectStore } from '../../stores/projectStore';
import type { ProjectDetail, ProjectFileItem, ResourceItem } from '../../types';
import { SkeletonLines } from '../common/LoadState';
import { FilePreviewModal } from '../file/FilePreviewModal';
import { Blank, IconButton, SearchAction, confirmDanger } from '../ui';
import ProjectFileList from './ProjectFileList';
import { fmtBytes, leafName } from './projectFileDisplay';
import { prepareProjectFolderDeletion } from './projectFolderDeletion';
import { t } from '../../i18n';

/** 项目文件夹里的文件。本机项目直接读电脑上的真实文件，增删在文件管理器里做。 */
export default function ProjectFilesPane({ project }: { project: ProjectDetail }) {
  const { fileRoot, filesLoading, filesError, refreshFiles, capacityUsed, capacityLimit, uploadFiles, removeFile, uploadProgress } = useProjectStore(useShallow(s => ({
    fileRoot: s.fileRoot, filesLoading: s.filesLoading, filesError: s.filesError, refreshFiles: s.refreshFiles,
    capacityUsed: s.capacityUsed, capacityLimit: s.capacityLimit, uploadFiles: s.uploadFiles, removeFile: s.removeFile,
    uploadProgress: s.uploadProgress
  })));
  const isLocal = project.kind === 'local';
  const canUpload = !isLocal && (project.permission === 'admin' || project.permission === 'edit');
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const [preview, setPreview] = useState<ProjectFileItem | null>(null);
  // Search runs on the server across every folder, once typing pauses (SearchAction debounces).
  const [keyword, setKeyword] = useState('');
  const query = keyword.trim();
  const [searchOpen, setSearchOpen] = useState<React.Key[]>([]);
  useResetOnChange([query], () => setSearchOpen([]));
  // Open folders survive a refresh (after an upload or a delete); search keeps its own.
  const [browseOpen, setBrowseOpen] = useState<React.Key[]>([]);

  const upload = useCallback(async (picked: File[]) => {
    if (!picked.length) return;
    const { succeeded, failed } = await uploadFiles(picked);
    if (!failed) message.success(t('已上传 {n} 个文件', { n: succeeded }));
    else message.error(t('已上传 {n} 个，{m} 个失败', { n: succeeded, m: failed }));
  }, [uploadFiles]);
  const { dragActive, dropZoneProps } = useFileDropZone(canUpload, dropped => void upload(Array.from(dropped)));
  const onPicked = (event: React.ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(event.target.files || []);
    event.target.value = '';
    void upload(picked);
  };

  const deleteFile = useCallback((file: ProjectFileItem) => confirmDanger({
    title: t('删除“{name}”？', { name: leafName(file) }),
    content: t('该文件将同时从“我的空间”中删除。'),
    onOk: async () => {
      try { await removeFile(file.artifact_id); } catch (error) { message.error((error as Error)?.message || t('删除失败')); throw error; }
    },
  }), [removeFile]);
  const deleteFolder = useCallback(async (path: string) => {
    try {
      const { fileCount, remove } = await prepareProjectFolderDeletion(project, path);
      confirmDanger({
        title: t('删除“{name}”？', { name: path }),
        content: t('文件夹内的 {n} 个文件将一并删除。', { n: fileCount }),
        onOk: async () => {
          try { await remove(); } catch (error) { message.error((error as Error)?.message || t('删除失败')); throw error; }
          // 列表刷新失败有自己的重试，不影响已经完成的删除。
          await refreshFiles().catch(() => {});
        },
      });
    } catch (error) { message.error((error as Error)?.message || t('删除失败')); }
  }, [project, refreshFiles]);

  const previewItem: ResourceItem | null = preview && {
    id: preview.artifact_id, origin: isLocal ? 'local' : 'cloud', file_id: preview.artifact_id, name: leafName(preview),
    mime_type: preview.mime_type, size: preview.size_bytes, download_url: preview.download_url,
    type: preview.mime_type?.startsWith('image/') ? 'image' : 'document', created_at: preview.created_at || '',
  };
  const fileCount = fileRoot?.file_count || 0;
  // Each new root page (a refresh) or query starts the list over.
  const [rootVersion, setRootVersion] = useState(0);
  useResetOnChange([fileRoot], () => setRootVersion(version => version + 1));
  const usage = t('{folder}：已用 {used}，共 {limit}', { folder: project.folder_name || project.name, used: fmtBytes(capacityUsed), limit: fmtBytes(capacityLimit || 0) });
  const empty = !fileCount && !filesError && !uploadProgress;
  return <div className={`jx-projectFiles${dragActive ? ' is-dropping' : ''}`} {...dropZoneProps}>
    {!(empty && canUpload && !filesLoading) && <div className="jx-projectRail-tools">
      {isLocal ? <span title={project.local_path || ''}>{project.local_path}</span>
        : <Tooltip title={usage}><span>{t('{n} 个文件', { n: fileCount })}</span></Tooltip>}
      {fileCount > 0 && <SearchAction debounce={250} value={keyword} onChange={setKeyword} placeholder={t('搜索文件')} />}
      {isLocal && project.local_path && <Button type="text" size="small"
        onClick={() => { window.location.href = '/__desktop/open-path?path=' + encodeURIComponent(project.local_path!); }}>{t('打开文件夹')}</Button>}
      {canUpload && <Dropdown trigger={['click']} menu={{ items: [
        { key: 'file', icon: <FileUp />, label: t('上传文件'), onClick: () => fileInput.current?.click() },
        { key: 'folder', icon: <FolderUp />, label: t('上传文件夹'), onClick: () => folderInput.current?.click() },
      ] }}><IconButton label={t('添加文件 / 文件夹')} icon={<Plus />} /></Dropdown>}
    </div>}
    {uploadProgress && <div className="jx-projectFiles-upload" role="status"><LoaderCircle className="jx-spin" aria-hidden="true" />
      {t('正在上传 {done} / {total}', { done: uploadProgress.done, total: uploadProgress.total })}</div>}
    {filesError && <Blank error title={t('项目文件加载失败')} detail={filesError} onRetry={() => void refreshFiles().catch(() => {})} />}
    {filesLoading && !fileRoot ? <SkeletonLines rows={4} /> : fileRoot && fileCount > 0
      ? <ProjectFileList key={`${project.project_id}:${rootVersion}:${query}`} projectId={project.project_id} root={fileRoot} query={query}
        canEdit={canUpload} expandedKeys={query ? searchOpen : browseOpen} onExpandedKeysChange={query ? setSearchOpen : setBrowseOpen}
        onPreview={setPreview} onDelete={deleteFile} onDeleteFolder={path => void deleteFolder(path)} />
      : empty && (canUpload ? <div className="jx-projectFiles-empty"><span>{t('拖拽文件到此处上传')}</span>
        <Button onClick={() => fileInput.current?.click()}>{t('上传')}</Button></div> : <Blank title={t('暂无文件')} />)}
    {dragActive && canUpload && <div className="jx-projectFiles-drop">{t('松开以上传到“{name}”', { name: project.name })}</div>}
    <input ref={fileInput} type="file" multiple hidden onChange={onPicked} />
    <input ref={folderInput} type="file" multiple hidden onChange={onPicked}
      // @ts-expect-error webkitdirectory 不是标准属性，各浏览器都支持
      webkitdirectory="" directory="" />
    <FilePreviewModal item={previewItem} title={preview ? leafName(preview) : undefined} onClose={() => setPreview(null)} />
  </div>;
}
