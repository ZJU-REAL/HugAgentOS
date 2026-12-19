import { Popover } from 'antd';
import type { CitationItem } from '../../types';
import { t } from '../../i18n';
import { resolvePluginCitationByType } from '../../utils/toolMeta';

const CITATION_ICON: Record<string, string> = { internet: '/icons/internet.png', knowledge_base: '/icons/knowledge.png', database: '/icons/database.png' };
const CITATION_LABEL: Record<string, string> = { internet: t('互联网'), knowledge_base: t('知识库'), database: t('数据库') };

function citationPresentation(sourceType: string): { icon: string | null; label: string } {
  if (CITATION_ICON[sourceType] || CITATION_LABEL[sourceType]) {
    return { icon: CITATION_ICON[sourceType] || null, label: CITATION_LABEL[sourceType] || t('来源') };
  }
  const contributed = resolvePluginCitationByType(sourceType);
  return { icon: contributed?.icon || null, label: contributed?.label || t('来源') };
}

export default function CitationBadge({ citId, citations, onCitationAction, anchorLabel }: {
  citId: string; citations: CitationItem[]; onCitationAction?: (citation: CitationItem) => void; anchorLabel?: string;
}) {
  const cit = citations.find((c) => c.id === citId);
  const { icon: iconPath, label } = cit ? citationPresentation(cit.source_type) : { icon: null, label: t('来源') };
  const canOpenDetail = !!cit && !!onCitationAction;
  const openDetail = () => { if (cit && onCitationAction) onCitationAction(cit); };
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
  const title = (cit?.title || '').trim();
  const fallbackLabel = !title ? label : title.length > 14 ? `${title.slice(0, 14)}…` : title;

  const hoverContent = cit ? (
    <div className="jx-citCard" role={canOpenDetail ? 'button' : undefined} tabIndex={canOpenDetail ? 0 : undefined}
      onClick={canOpenDetail ? openDetail : undefined} onKeyDown={onKeyDown}>
      <div className="jx-citCard-head">
        {iconPath ? <img src={iconPath} alt={label} style={{ width: 13, height: 13, verticalAlign: 'middle', objectFit: 'contain' }} /> : <span style={{ fontSize: 13 }}>📄</span>}
        <span className="jx-citCard-source">{label}</span>
        <span className="jx-citCard-anchor">{citId}</span>
      </div>
      <div className="jx-citCard-title">{cit.title}</div>
      {cit.snippet && <div className="jx-citCard-snippet">{cit.snippet.length > 180 ? cit.snippet.slice(0, 180) + '…' : cit.snippet}</div>}
      {(domain || canOpenDetail) && (
        <div className="jx-citCard-foot">
          {domain && <span className="jx-citCard-domain">{domain}</span>}
          {canOpenDetail && <span className="jx-citCard-action">{cit.source_type === 'internet' && openableUrl ? t('打开原文 →') : t('查看全文 →')}</span>}
        </div>
      )}
    </div>
  ) : <div className="jx-citCard jx-citCard--missing">{t('引用 {citId} 未找到', { citId })}</div>;

  return (
    <Popover content={hoverContent} trigger="hover" placement="top" arrow={{ pointAtCenter: true }}
      mouseEnterDelay={0.15} mouseLeaveDelay={0.1} classNames={{ root: 'jx-citPopover' }} styles={{ root: { zIndex: 9999 } }}>
      <span className="jx-citeRef" role="button" tabIndex={0} aria-label={cit ? `${label}：${cit.title}` : citId}
        onClick={canOpenDetail ? openDetail : undefined} onKeyDown={onKeyDown}>
        {iconPath && <img className="jx-citeRef-icon" src={iconPath} alt="" aria-hidden />}
        {anchorLabel || fallbackLabel}
      </span>
    </Popover>
  );
}
