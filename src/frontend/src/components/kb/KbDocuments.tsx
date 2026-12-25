import { useRef, useState, type ReactNode } from 'react';
import { Button, Dropdown } from 'antd';
import { ChevronLeft, ChevronRight, Eye, FileText, ListFilter, LoaderCircle, RefreshCw, Trash2 } from 'lucide-react';
import { deleteKBDocument } from '../../api';
import { useFileDropZone } from '../../hooks/useFileDropZone';
import { t } from '../../i18n';
import type { KBDocument, KBItem } from '../../types';
import { formatListTime } from '../../utils/listTime';
import { ContinuousLoadSentinel } from '../common';
import { Blank, confirmDanger, IconButton, List, ListSkeleton, MoreMenu, Page, Row, SearchAction, Section } from '../ui';
import { documentSize, isFailedStatus, isProcessingStatus } from './kbModel';
import { type useKbDocuments } from './useKbDocuments';
import { KbUpload } from './KbUpload';
import { KB_PAGE_SIZE, KB_UPLOAD_TYPES } from '../../constants/knowledge';

type Filter = 'all' | 'indexed' | 'processing' | 'failed';
const QUEUED = new Set(['waiting', 'pending', 'queued', 'queuing', 'waiting_indexing', 'paused']);

interface KbDocumentsProps {
  item: KBItem;
  listing: ReturnType<typeof useKbDocuments>;
  query: string;
  setQuery: (query: string) => void;
  onOpen: (doc: KBDocument) => void;
  onReindex: (doc: KBDocument) => void;
  onChanged: () => void;
  /** 列表上方要用户处理的事 */
  notice?: ReactNode;
}

export function KbDocuments({ item, listing, query, setQuery, onOpen, onReindex, onChanged, notice }: KbDocumentsProps) {
  const { documents, total, counts, loading, error, page, setPage, isMobile, reload } = listing;
  const [filter, setFilter] = useState<Filter>('all');
  const [files, setFiles] = useState<File[]>([]);
  const input = useRef<HTMLInputElement>(null);
  const pages = Math.ceil(total / KB_PAGE_SIZE);
  const uploadable = !!item.uploadable;
  const pick = () => input.current?.click();
  const { dragActive, dropZoneProps } = useFileDropZone(uploadable, dropped => setFiles(current => [...current, ...Array.from(dropped)]));

  const processing = documents.filter(doc => isProcessingStatus(doc.indexing_status));
  const failed = documents.filter(doc => isFailedStatus(doc.indexing_status));
  const ready = documents.filter(doc => !processing.includes(doc) && !failed.includes(doc));
  const filters: Array<{ key: Filter; label: string; count?: number }> = [
    { key: 'all', label: t('全部') }, { key: 'indexed', label: t('已完成'), count: counts.indexed },
    { key: 'processing', label: t('解析中'), count: counts.processing }, { key: 'failed', label: t('解析失败'), count: counts.failed },
  ];
  const remove = (doc: KBDocument) => confirmDanger({ title: t('删除“{name}”？', { name: doc.title || doc.id }), content: t('此操作无法恢复。'), onOk: async () => {
    await deleteKBDocument(item.id, doc.id);
    await reload();
    onChanged();
  } });
  const menu = (doc: KBDocument) => <MoreMenu items={[
    { key: 'open', icon: <Eye />, label: t('打开'), onClick: () => onOpen(doc) },
    ...(item.editable ? [{ key: 'reindex', icon: <RefreshCw />, label: t('重新解析'), onClick: () => onReindex(doc) }] : []),
    ...(item.deletable ? [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => remove(doc) }] : []),
  ]} />;
  const about = (doc: KBDocument) => doc.desc && doc.desc.trim() !== doc.title.trim() ? doc.desc : documentSize(doc);
  const row = (doc: KBDocument) => {
    const name = <span title={doc.title}>{doc.title || doc.id}</span>;
    if (isProcessingStatus(doc.indexing_status)) return <Row key={doc.id} title={name} detail={QUEUED.has((doc.indexing_status || '').toLowerCase()) ? t('排队中') : t('解析中')}
      end={<LoaderCircle className="jx-spin" />} onClick={() => onOpen(doc)} actions={item.deletable ? menu(doc) : undefined} />;
    if (isFailedStatus(doc.indexing_status)) {
      const retry = item.editable && <Button size="small" onClick={() => onReindex(doc)}>{t('更换解析方式')}</Button>;
      return <Row key={doc.id} title={name} error detail={<span title={doc.indexing_error}>{doc.indexing_error || t('解析失败')}</span>} end={retry} onClick={() => onOpen(doc)} actions={<>{retry}{menu(doc)}</>} />;
    }
    return <Row key={doc.id} title={name} detail={about(doc)} end={formatListTime(doc.created_at)} onClick={() => onOpen(doc)} actions={<><Button size="small" onClick={() => onOpen(doc)}>{t('打开')}</Button>{menu(doc)}</>} />;
  };
  const section = (key: Filter, title: string | null, rows: KBDocument[]) => rows.length > 0 && (filter === 'all' || filter === key)
    && <Section key={key} title={title}><List cols boxed className="jx-kbDocs">{rows.map(row)}</List></Section>;
  const shown = { all: documents, indexed: ready, processing, failed }[filter];
  const label = filters.find(({ key }) => key === filter)?.label;

  return <section className="jx-kbPane" aria-label={item.name} {...dropZoneProps}>
    {dragActive && <div className="jx-paneDrop" role="status"><span>{t('松开以上传到“{name}”', { name: item.name })}</span></div>}
    <input ref={input} type="file" multiple hidden accept={KB_UPLOAD_TYPES} onChange={event => { setFiles([...files, ...Array.from(event.target.files ?? [])]); event.target.value = ''; }} />
    <Page className="jx-spacePage" width="full" title={item.name} actions={<>
      <SearchAction value={query} onChange={setQuery} placeholder={t('搜索文档')} />
      <Dropdown trigger={['click']} placement="bottomRight" menu={{ selectedKeys: [filter], onClick: ({ key }) => setFilter(key as Filter),
        items: filters.map(({ key, label: text, count }) => ({ key, label: <span className="jx-spaceUsage"><span>{text}</span>{key !== filter && <span>{count}</span>}</span> })) }}>
        <IconButton label={t('筛选')} icon={<ListFilter />} active={filter !== 'all'} />
      </Dropdown>
      {uploadable && <Button type="primary" onClick={pick}>{t('上传')}</Button>}
    </>}>
      {notice}
      {files.length > 0 && <KbUpload item={item} files={files} setFiles={setFiles} onProgress={done => { void reload(); if (done) onChanged(); }} />}
      {error ? <Blank inline error title={t('文档加载失败：{reason}', { reason: error })} onRetry={() => void reload()} />
        : loading ? <ListSkeleton boxed />
        : shown.length ? null
        : query.trim() ? <Blank inline title={t('未找到“{name}”', { name: query.trim() })} action={<Button size="small" onClick={() => setQuery('')}>{t('清除搜索')}</Button>} />
        : documents.length ? <Blank inline title={t('当前页没有“{name}”的文档', { name: label ?? '' })} action={<Button size="small" onClick={() => setFilter('all')}>{t('查看全部')}</Button>} />
        : uploadable ? !files.length && <Blank onPick={pick} title={t('将文件拖到这里，或点击上传')} />
        : <Blank icon={<FileText />} title={t('暂无文档')} />}
      {section('processing', t('解析中 {n}', { n: processing.length }), processing)}
      {section('failed', t('解析失败'), failed)}
      {section('indexed', processing.length || failed.length ? t('已完成') : null, ready)}
      {isMobile ? <ContinuousLoadSentinel hasMore={documents.length < total && documents.length >= page * KB_PAGE_SIZE} count={documents.length} onMore={() => setPage(value => value + 1)} />
        : pages > 1 && <nav className="jx-kbPages" aria-label={t('分页')}>
          <span>{t('第 {n} 页，共 {total} 页', { n: page, total: pages })}</span>
          <IconButton label={t('上一页')} icon={<ChevronLeft />} disabled={page <= 1} onClick={() => setPage(page - 1)} />
          <IconButton label={t('下一页')} icon={<ChevronRight />} disabled={page >= pages} onClick={() => setPage(page + 1)} />
        </nav>}
    </Page>
  </section>;
}
