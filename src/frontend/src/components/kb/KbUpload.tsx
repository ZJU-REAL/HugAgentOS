import { useEffect, useState } from 'react';
import { Button, Dropdown, Modal, Select, message } from 'antd';
import { ChevronDown, X } from 'lucide-react';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { getPrivateKbUsage, previewChunks, uploadKBDocument } from '../../api';
import { t } from '../../i18n';
import type { ChunkPreviewResult, KBItem, StorageUsage } from '../../types';
import { formatStorageSize } from '../../utils/storageSize';
import { AskCard, Blank, IconButton, List, Row } from '../ui';
import { CHUNK_METHOD_OPTIONS } from './chunkMethods';
import { IndexingConfigFields } from './IndexingConfigFields';
import { isPrivateKb } from './kbModel';
import { useIndexingConfig } from './useIndexingConfig';

const MB = 1024 * 1024;
export const KB_UPLOAD_TYPES = '.pdf,.docx,.doc,.wps,.txt,.md,.csv,.json,.xlsx,.xls,.et,.dps,.png,.jpg,.jpeg,.webp,.gif';

type Indexing = ReturnType<typeof useIndexingConfig>;

function ChunkPreview({ files, indexing, onUpload, onClose }: { files: File[]; indexing: Indexing; onUpload: () => void; onClose: () => void }) {
  const [index, setIndex] = useState(0);
  const [result, setResult] = useState<ChunkPreviewResult | null>(null);
  const [error, setError] = useState('');
  const file = files[index] ?? files[0];
  const settings = JSON.stringify([indexing.chunkMethod, indexing.config]);
  useResetOnChange([file, settings], () => { setResult(null); setError(''); });
  useEffect(() => {
    let active = true;
    const timer = setTimeout(() => {
      const [method, config] = JSON.parse(settings) as [string, Indexing['config']];
      previewChunks(file, method, config.parent_chunk_size, config.child_chunk_size, config.overlap_tokens, config.parent_child_indexing, config.separators, config.child_separators)
        .then(value => { if (active) setResult(value); }, reason => { if (active) setError(reason instanceof Error ? reason.message : String(reason)); });
    }, 400);
    return () => { active = false; clearTimeout(timer); };
  }, [file, settings]);
  return <Modal open centered closable={false} width={840} className="jx-kbChunking" onCancel={onClose} title={<div className="jx-kbChunkingHead">{t('分块预览')}
    {files.length > 1 ? <Select value={index} onChange={setIndex} popupMatchSelectWidth={false} options={files.map((item, value) => ({ value, label: item.name }))} /> : <span>{file.name}</span>}
  </div>} footer={<>
    <span>{result && (result.total_children ? t('分成 {n} 块，{m} 小块', { n: result.total_chunks, m: result.total_children }) : t('分成 {n} 块', { n: result.total_chunks }))}</span>
    <Button type="text" onClick={onClose}>{t('取消')}</Button>
    <Button type="primary" onClick={onUpload}>{t('上传 {n} 个文件', { n: files.length })}</Button>
  </>}>
    <div className="jx-kbChunkingBody">
      <IndexingConfigFields s={indexing.fields} />
      <ol aria-busy={!result && !error}>
        {error ? <Blank inline error title={error} /> : !result ? <Blank inline title={t('分块中')} /> : result.chunks.map(chunk => <li key={chunk.index}>
          <span>{chunk.index + 1}</span>
          <div>{chunk.content}{chunk.children_preview.length > 0 && <ul>{chunk.children_preview.map(child => <li key={child.index}>{child.content}</li>)}</ul>}</div>
          <span>{chunk.token_count}</span>
        </li>)}
      </ol>
    </div>
  </Modal>;
}

/** 选好文件以后：确认一下就传，读文档在后台进行。 */
export function KbUpload({ item, files, setFiles, onProgress }: { item: KBItem; files: File[]; setFiles: (files: File[]) => void; /** 每传完一个文件回调一次，最后一个时 done 为 true */ onProgress: (done: boolean) => void }) {
  const indexing = useIndexingConfig();
  const [previewing, setPreviewing] = useState(false);
  const [usage, setUsage] = useState<StorageUsage | null>(null);
  const isPrivate = isPrivateKb(item);
  useEffect(() => {
    if (!isPrivate) return;
    const abort = new AbortController();
    getPrivateKbUsage(abort.signal).then(setUsage, () => undefined);
    return () => abort.abort();
  }, [isPrivate]);
  const limit = Math.min(100, usage?.file_limit_mb || 100);
  const oversized = files.filter(file => file.size > limit * MB);
  const left = usage?.quota_mb && usage.used_bytes !== null ? Math.max(usage.quota_mb * MB - usage.used_bytes, 0) : Infinity;
  const full = files.reduce((sum, file) => sum + file.size, 0) > left;

  function upload() {
    setFiles([]);
    void (async () => {
      const failed: string[] = [];
      let reason = '';
      for (const [index, file] of files.entries()) {
        // 一个文件失败不该连累后面的：继续传完，最后一次性报出来
        try { await uploadKBDocument(item.id, file, undefined, indexing.config, indexing.chunkMethod); } catch (error) {
          failed.push(file.name);
          reason ||= error instanceof Error ? error.message : String(error);
        }
        onProgress(index === files.length - 1);
      }
      if (failed.length) void message.error({ duration: 6, content: t('上传失败：{names}（{reason}）', { names: failed.slice(0, 3).join('、'), reason }) });
    })();
  }

  return <AskCard title={t('上传 {n} 个文件到“{name}”', { n: files.length, name: item.name })} actions={<>
    <Button type="primary" disabled={oversized.length > 0 || full} onClick={upload}>{t('上传')}</Button>
    <Button onClick={() => setPreviewing(true)}>{t('预览分块')}</Button>
    <Button type="text" onClick={() => setFiles([])}>{t('取消')}</Button>
    <Dropdown trigger={['click']} menu={{ selectable: true, selectedKeys: [indexing.chunkMethod], items: CHUNK_METHOD_OPTIONS.map(({ value, label }) => ({ key: value, label })),
      onClick: ({ key }) => indexing.fields.setChunkMethod(key) }}>
      <Button type="text" className="jx-kbUploadKind">{CHUNK_METHOD_OPTIONS.find(({ value }) => value === indexing.chunkMethod)?.label}<ChevronDown /></Button>
    </Dropdown>
  </>}>
    <List className="jx-kbUploadFiles">{files.map((file, index) => <Row key={`${index}-${file.name}`} title={file.name}
      end={<>{formatStorageSize(file.size)}<IconButton label={t('移除 {name}', { name: file.name })} icon={<X />} onClick={() => setFiles(files.filter(other => other !== file))} /></>} />)}</List>
    {oversized.length > 0 && <Blank inline error title={t('{n} 个文件超过 {limit} MB', { n: oversized.length, limit })}
      action={<Button size="small" onClick={() => setFiles(files.filter(file => !oversized.includes(file)))}>{t('移除')}</Button>} />}
    {full && <Blank inline error title={t('私有知识库剩余空间 {size}', { size: formatStorageSize(left) })} />}
    {previewing && <ChunkPreview files={files} indexing={indexing} onClose={() => setPreviewing(false)} onUpload={upload} />}
  </AskCard>;
}
