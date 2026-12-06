import type { KBDocumentItem, KBDocumentStatusCounts } from '../../api';
import { t, tCtx } from '../../i18n';
import type { KBDocument, KBItem } from '../../types';
import { formatStorageSize } from '../../utils/storageSize';

const PROCESSING_DOC_STATUSES = new Set([
  'processing', 'indexing', 'waiting', 'pending', 'finalizing', 'parsing',
  'queued', 'queuing', 'waiting_indexing', 'paused',
]);
const FAILED_DOC_STATUSES = new Set(['failed', 'error']);


/** 只有自己的库算私有；公共库和授权给自己的共享库都算公共。 */
export function isPrivateKb(item: Pick<KBItem, 'visibility' | 'is_public'>): boolean {
  return item.visibility ? item.visibility === 'private' : !item.is_public;
}

function parseDocumentTimestamp(rawValue: unknown): number | undefined {
  if (rawValue === null || rawValue === undefined || rawValue === '') return undefined;

  if (typeof rawValue === 'number' && Number.isFinite(rawValue)) {
    return rawValue < 1e12 ? rawValue * 1000 : rawValue;
  }

  if (typeof rawValue === 'string') {
    const trimmed = rawValue.trim();
    if (!trimmed) return undefined;

    if (/^\d+$/.test(trimmed)) {
      const numericValue = Number(trimmed);
      if (!Number.isFinite(numericValue)) return undefined;
      return numericValue < 1e12 ? numericValue * 1000 : numericValue;
    }

    const parsedValue = Date.parse(trimmed);
    return Number.isNaN(parsedValue) ? undefined : parsedValue;
  }

  return undefined;
}

export function mapDocument(raw: KBDocumentItem): KBDocument {
  const createdAtRaw = raw?.created_at ?? raw?.uploaded_at ?? raw?.createdAt ?? raw?.uploadedAt;
  const createdAt = parseDocumentTimestamp(createdAtRaw);
  const wordCount = typeof raw?.word_count === 'number'
    ? raw.word_count
    // null（尚未分块）不能被 Number() 变成 0 字
    : raw?.word_count != null && Number.isFinite(Number(raw.word_count))
      ? Number(raw.word_count)
      : undefined;
  const sizeBytes = typeof raw?.size_bytes === 'number'
    ? raw.size_bytes
    : typeof raw?.size === 'number'
      ? raw.size
      : Number.isFinite(Number(raw?.size_bytes))
        ? Number(raw.size_bytes)
        : Number.isFinite(Number(raw?.size))
          ? Number(raw.size)
          : undefined;

  return {
    id: String(raw?.id ?? raw?.document_id ?? ''),
    title: String(raw?.title ?? raw?.name ?? raw?.filename ?? ''),
    desc: raw?.desc ?? raw?.filename ?? undefined,
    content: typeof raw?.content === 'string' ? raw.content : undefined,
    indexing_status: raw?.indexing_status ?? undefined,
    indexing_error: typeof raw?.indexing_error === 'string' ? raw.indexing_error : undefined,
    word_count: wordCount,
    size_bytes: sizeBytes,
    created_at: createdAt && !Number.isNaN(createdAt) ? createdAt : undefined,
    filename: raw?.filename || undefined,
    original_available: raw?.original_available === true,
  };
}

export function isProcessingStatus(status: string | undefined) {
  return PROCESSING_DOC_STATUSES.has((status || '').toLowerCase());
}

export function isFailedStatus(status: string | undefined) {
  return FAILED_DOC_STATUSES.has((status || '').toLowerCase());
}

export function summarizePageStatuses(documents: KBDocument[]): KBDocumentStatusCounts {
  return documents.reduce<KBDocumentStatusCounts>((counts, doc) => {
    if (isProcessingStatus(doc.indexing_status)) counts.processing += 1;
    else if (isFailedStatus(doc.indexing_status)) counts.failed += 1;
    else counts.indexed += 1;
    return counts;
  }, { indexed: 0, processing: 0, failed: 0 });
}

/** 字数优先；后端只给文件大小时退而显示大小，不编 0 出来 */
export function documentSize(doc: KBDocument): string {
  if (doc.word_count !== undefined) return t('{n} 字', { n: doc.word_count.toLocaleString() });
  return doc.size_bytes ? formatStorageSize(doc.size_bytes) : '';
}

/** 简介里「规则说明：」后面是给模型看的 */
export const kbSummary = (item: Pick<KBItem, 'desc'>) => (item.desc || '').split('规则说明：')[0].trim();

const WIKI_TYPE_LABELS: Record<string, string> = {
  concept: tCtx('wiki', '概念'), entity: t('实体'), synthesis: t('综述'), comparison: t('对比'), summary: t('文档摘要'),
};
export const wikiTypeLabel = (type: string, label?: string) => label || WIKI_TYPE_LABELS[type] || '';
