import { useCallback, type ReactNode } from 'react';
import { getCitationOutputSlice } from '../../utils/citations';
import { KBAssetThumbs } from '../kb/KBAssetThumbs';
import { extractAssetRefs, type KBAssetRef } from '../kb/kbAssets';
import { DataView } from '../tool/renderers/DataView';
import { CitedTextBody } from '../common/CitedTextBody';
import { useUIStore } from '../../stores';
import type { ChatMessage, CitationItem } from '../../types';
import { t } from '../../i18n';
function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? value as Record<string, unknown> : {};
}

export function useMessageCitation(m: ChatMessage) {
  const setDetailModal = useUIStore((s) => s.setDetailModal);
  return useCallback((citation: CitationItem) => {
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

    // 兜底：优先展示这次工具调用的完整结果并定位高亮；整体型锚点的 snippet 只是后端截的前 500 字。
    const title = citation.title || t('引用详情');
    const outputText = typeof output === 'string' ? output : '';
    // 取不到本次工具结果时 getCitationOutputSlice 会拿 snippet 造一份兜底，那种情况没有增量信息
    const hasFullOutput = (typeof output === 'object' && output !== null)
      || outputText.length > (citation.snippet || '').length;
    if (hasFullOutput) {
      show(title, typeof output === 'string' && !/^\s*[[{]/.test(output)
        ? cited(output)
        : <DataView value={output} focus={citation.snippet} maxHeight={520} />);
      return;
    }
    show(title, <div className="jx-tr-detailBody">{citation.snippet || t('暂无内容')}</div>);
  }, [m.toolCalls, setDetailModal]);
}
