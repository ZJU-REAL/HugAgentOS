import { useCallback, type ReactNode } from 'react';
import { getCitationOutputSlice } from '../../utils/citations';
import { KBAssetThumbs } from '../kb/KBAssetThumbs';
import { extractAssetRefs, type KBAssetRef } from '../kb/kbAssets';
import { CitedTextBody } from '../common/CitedTextBody';
import { useChatStore, useUIStore } from '../../stores';
import { CitedRecordDetail } from '../citation/SourceCitation';
import { hasPlaceholderTitle } from '../../utils/citationPreview';
import { resolveToolDisplayName } from '../../utils/toolMeta';
import { DatabaseCitationDetail } from '../citation/DatabaseCitation';
import { databaseCitationSubject, databaseSourceName, databaseToolSuffix } from '../../utils/databaseTools';
import type { ChatMessage, CitationItem } from '../../types';
import { t } from '../../i18n';
function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? value as Record<string, unknown> : {};
}

export function useMessageCitation(m: ChatMessage, chatId: string) {
  const setDetailModal = useUIStore((s) => s.setDetailModal);
  return useCallback((citation: CitationItem) => {
    if (databaseToolSuffix(citation.tool_name)) {
      setDetailModal({
        title: `${databaseSourceName(citation.tool_name)} · ${databaseCitationSubject(citation)}`,
        body: <DatabaseCitationDetail citation={citation} origin={{ chatId, messageUid: m.uid }} />,
      });
      return;
    }
    // A fetched page opens like a search hit: its card says "open source" too.
    if (citation.source_type === 'internet' && /^https?:\/\//i.test(citation.url || '')) {
      window.open(citation.url, '_blank', 'noopener,noreferrer');
      return;
    }
    const { toolName, output } = getCitationOutputSlice(citation, m.toolCalls);
    const show = (title: string, body: ReactNode) => setDetailModal({ title, body });
    const cited = (text: string) => <CitedTextBody className="jx-tr-detailBody" text={text} highlight={citation.snippet} />;
    const empty = <div className="jx-tr-detailBody">{t('暂无内容')}</div>;

    if (toolName === 'internet_search') {
      const data = record(output);
      const searchResult = record(data.result ?? data);
      const first = record(Array.isArray(searchResult.results) ? searchResult.results[0] : undefined);
      const targetUrl = String(first.url || citation.url || '');
      if (targetUrl) {
        window.open(targetUrl, '_blank', 'noopener,noreferrer');
        return;
      }
      show(String(first.title || citation.title || t('互联网搜索结果')),
        cited(String(first.content || first.snippet || citation.snippet || t('暂无内容'))));
      return;
    }

    if (toolName === 'retrieve_dataset_content') {
      const data = record(output);
      const item = record(Array.isArray(data.items) ? data.items[0] : undefined);
      const docName = String(item['文件名称'] || item.title || item.document_name || citation.title || t('未知文档'));
      const content = String(item['文件内容'] || item.content || citation.snippet || '');
      show(docName, content ? cited(content) : empty);
      return;
    }

    if (toolName === 'retrieve_local_kb') {
      const data = record(output);
      const item = record(Array.isArray(data.items) ? data.items[0] : undefined);
      const docName = String(item.title || citation.title || t('未知文档'));
      const content = String(item.content || citation.snippet || '');
      // 检索结果带回结构化 images；历史命中没有，退回从正文里抠资产链接。
      const assets: KBAssetRef[] = Array.isArray(item.images) && item.images.length
        ? item.images as KBAssetRef[]
        : extractAssetRefs(content);
      show(docName, <>
        {content ? cited(content) : assets.length === 0 && empty}
        {assets.length > 0 && <KBAssetThumbs assets={assets} />}
      </>);
      return;
    }

    const name = resolveToolDisplayName({ name: citation.tool_name || '' }, useChatStore.getState().toolDisplayNames);
    show(hasPlaceholderTitle(citation) ? (name === citation.tool_name ? t('引用详情') : name) : citation.title,
      <CitedRecordDetail citation={citation} origin={{ chatId, messageUid: m.uid }} />);
  }, [m.toolCalls, m.uid, chatId, setDetailModal]);
}
