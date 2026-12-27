import type { ReactNode } from 'react';
import { useCitationToolCall, type CitationOrigin } from '../../hooks/useCitationToolCall';
import { useToolCapabilityResolver } from '../../hooks/useToolCapability';
import { useChatStore } from '../../stores/chatStore';
import { citedRecord, fieldsSummary, hasPlaceholderTitle, previewCitation, readPage, readPassage } from '../../utils/citationPreview';
import { resolveToolDisplayName } from '../../utils/toolMeta';
import { toolIconKind } from '../../utils/toolActionLabel';
import type { CitationItem } from '../../types';
import { DataView } from '../tool/renderers/DataView';
import { CitationCardFrame, CitationFields } from './CitationCardParts';
import { t } from '../../i18n';

const CARD_FIELDS = 4;

interface SourceCitationCardProps {
  citation: CitationItem;
  origin: CitationOrigin | null;
  icon: ReactNode;
  /** Kind of source ("Internet", "Knowledge base"); empty for tools without one. */
  label: string;
  domain: string;
  action?: ReactNode;
}

/** Search hits and knowledge passages carry their text in the citation; everything else is read from the call. */
const isPassage = (citation: CitationItem) => (citation.item_index ?? 0) >= 0 && !!citation.snippet
  && (citation.source_type === 'internet' || citation.source_type === 'knowledge_base');

function PassageCard({ citation, icon, label, domain, action }: SourceCitationCardProps) {
  const passage = readPassage(citation.snippet, citation.title);
  if (citation.source_type === 'internet') {
    return <CitationCardFrame icon={icon} source={passage.source || domain || label} meta={passage.date} title={citation.title}
      text={[passage.heading, passage.text].filter(Boolean).join(' ')} footer={passage.source ? domain : ''} action={action} />;
  }
  return <CitationCardFrame icon={icon} source={citation.title || label} heading={passage.heading} text={passage.text} footer={citation.title ? label : ''} action={action} />;
}

/** Names a tool the way the rest of the chat does: its display name, else the connector it belongs to. */
function useToolSource(citation: CitationItem, displayName: string | undefined): { source: string; meta: string } {
  const names = useChatStore((s) => s.toolDisplayNames);
  const capability = useToolCapabilityResolver()({ name: citation.tool_name });
  const name = resolveToolDisplayName({ name: citation.tool_name, displayName }, names);
  if (name !== citation.tool_name) return { source: name, meta: '' };
  return capability?.name && capability.name !== name ? { source: capability.name, meta: name } : { source: name || t('来源'), meta: '' };
}

function ToolResultCard({ citation, origin, icon, label, domain, action }: SourceCitationCardProps) {
  const { tool, loading } = useCitationToolCall(citation, origin);
  const toolSource = useToolSource(citation, tool?.displayName);
  const { record, preview } = previewCitation(citation, (loading ? null : tool?.output) ?? citation.snippet);
  const named = hasPlaceholderTitle(citation) ? '' : citation.title;

  if (citation.source_type === 'internet') {
    const page = record && typeof record === 'object' ? String((record as { result?: unknown }).result ?? '') : '';
    return <CitationCardFrame icon={icon} source={domain || label} title={preview.title || named} loading={loading && !preview.text}
      text={page ? readPage(page, preview.title) : preview.text} action={action} />;
  }
  if (citation.source_type === 'knowledge_base' || toolIconKind(citation.tool_name) === 'fileRead') {
    return <CitationCardFrame icon={icon} source={preview.title || named || toolSource.source} heading={preview.heading} text={preview.text}
      loading={loading && !preview.text} footer={label || toolSource.source} action={action} />;
  }
  const index = citation.item_index ?? -1;
  return (
    <CitationCardFrame icon={icon} source={label || toolSource.source} meta={toolSource.meta || (index >= 0 ? t('第 {n} 条', { n: index + 1 }) : '')}
      title={preview.title || named} heading={preview.heading} text={preview.text} loading={loading && !preview.text}
      footer={fieldsSummary(preview.fields.length, CARD_FIELDS)} action={action}>
      {preview.fields.length > 0 && <CitationFields fields={preview.fields} limit={CARD_FIELDS} />}
    </CitationCardFrame>
  );
}

/** Hover card of every citation that is not a database result. */
export function SourceCitationCard(props: SourceCitationCardProps) {
  return isPassage(props.citation) ? <PassageCard {...props} /> : <ToolResultCard {...props} />;
}

/** The cited entry in full, for the detail dialog. */
export function CitedRecordDetail({ citation, origin }: { citation: CitationItem; origin: CitationOrigin | null }) {
  const { tool, loading } = useCitationToolCall(citation, origin);
  if (loading) return <div className="jx-tr-empty" role="status">{t('正在加载结果…')}</div>;
  return <DataView value={citedRecord(citation, tool?.output ?? citation.snippet)} focus={citation.snippet} maxHeight={520} />;
}
