import { memo, useEffect, useMemo, useState } from 'react';
import { Tree } from 'antd';
import { ChevronRight, Eye, Trash2 } from 'lucide-react';
import type { DataNode } from 'antd/es/tree';
import type { ProjectFileItem } from '../../types';
import { t } from '../../i18n';
import { formatDayLabel } from '../../utils/listTime';
import { FileGlyph, IconButton } from '../ui';
import { fmtBytes, leafName } from './projectFileDisplay';

interface FileNode extends DataNode {
  file?: ProjectFileItem;
  folderPath?: string;
  fileCount?: number;
  children?: FileNode[];
}
interface Props {
  files: ProjectFileItem[];
  canEdit: boolean;
  /** 搜索时直接展开所有文件夹 */
  expandAll?: boolean;
  onPreview: (file: ProjectFileItem) => void;
  onDelete: (file: ProjectFileItem) => void;
  onDeleteFolder: (name: string) => void;
}

const viewportHeight = () => Math.max(240, window.innerHeight - 120);

/** Mount controls only for viewport rows, even when one folder has thousands of files. */
export default memo(function ProjectFileList({ files, canEdit, expandAll, onPreview, onDelete, onDeleteFolder }: Props) {
  const treeData = useMemo(() => {
    const folders = new Map<string, FileNode>();
    const roots: FileNode[] = [];
    for (const file of files) {
      let siblings = roots;
      let path = '';
      for (const part of (file.folder_path || '').split('/').filter(Boolean)) {
        path = path ? `${path}/${part}` : part;
        let folder = folders.get(path);
        if (!folder) {
          folder = { key: 'folder:' + path, title: part, folderPath: path, fileCount: 0, children: [] };
          folders.set(path, folder);
          siblings.push(folder);
        }
        folder.fileCount! += 1;
        siblings = folder.children!;
      }
      siblings.push({ key: 'file:' + file.id, title: leafName(file), file, isLeaf: true });
    }
    // Keep folders before files at every level without sorting the whole inventory.
    for (const nodes of [roots, ...Array.from(folders.values(), folder => folder.children!)]) {
      nodes.sort((a, b) => Number(!!a.file) - Number(!!b.file));
    }
    return roots;
  }, [files]);

  const [expandedKeys, setExpandedKeys] = useState<React.Key[]>([]);
  const folderKeys = useMemo(() => {
    const keys: React.Key[] = [];
    const visit = (nodes: FileNode[]) => nodes.forEach(node => { if (!node.file) { keys.push(node.key); visit(node.children!); } });
    if (expandAll) visit(treeData);
    return keys;
  }, [treeData, expandAll]);
  useEffect(() => { if (expandAll) setExpandedKeys(folderKeys); }, [expandAll, folderKeys]);
  // 列表占满资料栏；虚拟滚动需要一个确定的高度。
  const [height, setHeight] = useState(viewportHeight);
  useEffect(() => {
    const update = () => setHeight(viewportHeight());
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, []);

  return <Tree<FileNode> className="jx-projectFiles-tree" treeData={treeData} height={height} itemHeight={36} switcherIcon={null}
    virtual blockNode selectable={false} expandedKeys={expandedKeys} onExpand={setExpandedKeys}
    onClick={(_, node) => {
      if (node.file) return;
      setExpandedKeys(previous => previous.includes(node.key) ? previous.filter(key => key !== node.key) : [...previous, node.key]);
    }}
    titleRender={node => {
      const file = node.file;
      // 行内按钮自己接管焦点和键盘：事件冒到 Tree 会激活第一行，把目标滚走。
      const guard = { onFocus: (event: React.FocusEvent) => event.stopPropagation(), onKeyDown: (event: React.KeyboardEvent) => event.stopPropagation() };
      if (!file) return <span className="jx-projectFiles-row jx-revealHost is-folder" {...guard}>
        <ChevronRight aria-hidden="true" className={expandedKeys.includes(node.key) ? 'is-open' : ''} />
        <span className="jx-projectFiles-name" title={String(node.title)}>{node.title as string}</span>
        <span className="jx-projectFiles-meta">{t('{n} 个', { n: node.fileCount! })}</span>
        {canEdit && <span className="jx-projectFiles-actions jx-revealSwap">{/* layout-ok: one icon button */}
          <IconButton label={t('删除文件夹')} icon={<Trash2 />} onClick={event => { event.stopPropagation(); onDeleteFolder(node.folderPath!); }} />
        </span>}
      </span>;
      return <span className="jx-projectFiles-row jx-revealHost" {...guard}>
        <button type="button" className="jx-projectFiles-open" onClick={() => onPreview(file)} title={file.name}>
          <FileGlyph name={file.name} /><span className="jx-projectFiles-name">{leafName(file)}</span>
        </button>
        <span className="jx-projectFiles-meta"><time className="jx-revealHide">{formatDayLabel(file.created_at)}</time><span className="jx-revealSwap">{fmtBytes(file.size_bytes || 0)}</span></span>
        <span className="jx-projectFiles-actions jx-revealSwap">{/* layout-ok: two icon buttons */}
          <IconButton label={t('预览')} icon={<Eye />} onClick={() => onPreview(file)} />
          {canEdit && <IconButton label={t('删除')} icon={<Trash2 />} onClick={() => onDelete(file)} />}
        </span>
      </span>;
    }} />;
});
