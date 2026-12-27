import { useState } from 'react';
import { Popover } from 'antd';
import type { CitationItem } from '../../types';
import { t } from '../../i18n';
import { resolvePluginCitationByType, resolveToolDisplayName } from '../../utils/toolMeta';
import { hasPlaceholderTitle } from '../../utils/citationPreview';
import { toolIconKind } from '../../utils/toolActionLabel';
import { useChatStore } from '../../stores/chatStore';
import { databaseSourceName, databaseToolSuffix } from '../../utils/databaseTools';
import type { ToolIconKind } from '../../utils/toolIconKind';
import { ToolIcon } from '../tool/toolIcons';
import { useToolMessageIdentity } from '../tool/ToolMessageContext';
import { DatabaseCitationCard } from './DatabaseCitation';
import { SourceCitationCard } from './SourceCitation';

const CITATION_ICON: Record<string, ToolIconKind> = { internet: 'globe', knowledge_base: 'knowledge', database: 'database' };
const CITATION_LABEL: Record<string, string> = { internet: t('互联网'), knowledge_base: t('知识库'), database: t('数据库') };

/** `icon` is one of our line icons; `logo` is the image a plugin contributes for its own source type.
 *  `label` is empty when the source is just a tool without a kind of its own. */
function citationPresentation(citation: CitationItem | undefined): { icon: ToolIconKind; logo?: string; label: string } {
  if (!citation) return { icon: 'notes', label: t('来源') };
  if (databaseToolSuffix(citation.tool_name)) return { icon: 'database', label: databaseSourceName(citation.tool_name) };
  const icon = CITATION_ICON[citation.source_type];
  if (icon) return { icon, label: CITATION_LABEL[citation.source_type] };
  const contributed = resolvePluginCitationByType(citation.source_type);
  return { icon: toolIconKind(citation.tool_name || ''), logo: contributed?.icon, label: contributed?.label || '' };
}

/** Chip text for a tool result nobody named: the tool's display name, or just "source". */
function toolLabel(citation: CitationItem): string {
  const name = resolveToolDisplayName({ name: citation.tool_name || '' }, useChatStore.getState().toolDisplayNames);
  return name && name !== citation.tool_name ? name : t('来源');
}

export default function CitationBadge({ citId, citations, onCitationAction, anchorLabel }: {
  citId: string; citations: CitationItem[]; onCitationAction?: (citation: CitationItem) => void; anchorLabel?: string;
}) {
  const cit = citations.find((c) => c.id === citId);
  const origin = useToolMessageIdentity();
  const { icon, logo, label } = citationPresentation(cit);
  const isDatabase = !!cit && !!databaseToolSuffix(cit.tool_name);
  const canOpenDetail = !!cit && !!onCitationAction;
  const [hovering, setHovering] = useState(false);
  // The card would otherwise stay on top of the dialog it opened.
  const openDetail = () => { setHovering(false); if (cit && onCitationAction) onCitationAction(cit); };
  const onKeyDown = canOpenDetail ? (e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openDetail(); } } : undefined;

  let openableUrl = '', domain = '';
  const rawUrl = (cit?.url || '').trim();
  if (rawUrl) {
    try {
      const u = new URL(rawUrl);
      if (u.protocol === 'http:' || u.protocol === 'https:') openableUrl = u.href;
      domain = u.hostname.replace(/^www\./, '');
    } catch { domain = rawUrl.slice(0, 40); }
  }
  const title = !cit || hasPlaceholderTitle(cit) ? '' : cit.title.trim();
  const sourceName = label || (cit ? toolLabel(cit) : t('来源'));
  const fallbackLabel = !title ? sourceName : title.length > 14 ? `${title.slice(0, 14)}…` : title;

  const action = canOpenDetail && (
    <span className="jx-citCard-action">{cit.source_type === 'internet' && openableUrl ? t('打开原文') : isDatabase || !label ? t('查看全部') : t('查看全文')}</span>
  );
  const hoverContent = cit ? (
    <div className="jx-citCard" role={canOpenDetail ? 'button' : undefined} tabIndex={canOpenDetail ? 0 : undefined}
      onClick={canOpenDetail ? openDetail : undefined} onKeyDown={onKeyDown}>
      {isDatabase ? <DatabaseCitationCard citation={cit} origin={origin} action={action} />
        : <SourceCitationCard citation={cit} origin={origin} label={label} domain={domain} action={action}
            icon={logo ? <img src={logo} alt="" className="jx-citCard-icon" /> : <ToolIcon kind={icon} className="jx-citCard-icon" />} />}
    </div>
  ) : <div className="jx-citCard jx-citCard--missing">{t('引用 {citId} 未找到', { citId })}</div>;

  return (
    <Popover open={hovering} onOpenChange={setHovering} content={hoverContent} trigger="hover" placement="top" arrow={false}
      mouseEnterDelay={0.15} mouseLeaveDelay={0.1} classNames={{ root: 'jx-citPopover' }} styles={{ root: { zIndex: 9999 } }}>
      <span className="jx-citeRef" role="button" tabIndex={0} aria-label={cit ? [sourceName, title || anchorLabel].filter(Boolean).join('：') : citId}
        onClick={canOpenDetail ? openDetail : undefined} onKeyDown={onKeyDown}>
        {logo ? <img className="jx-citeRef-icon" src={logo} alt="" aria-hidden /> : <ToolIcon kind={icon} className="jx-citeRef-icon" />}
        {anchorLabel || fallbackLabel}
      </span>
    </Popover>
  );
}
