import { useState, type ReactNode } from 'react';
import { ToolIcon } from './toolIcons';
import { ShimmerText } from '../common/ShimmerText';
import { t } from '../../i18n';
import { useCollapseHeight } from '../../hooks/useCollapseHeight';

export function StepRowShell({
  expanded, canExpand, onToggle, header, subContent, hasBody, body,
}: {
  expanded: boolean; canExpand: boolean; onToggle: () => void;
  header: ReactNode; subContent?: ReactNode; hasBody: boolean; body?: ReactNode;
}) {
  const collapseRef = useCollapseHeight(expanded);
  return (
    <div className="jx-tcr">
      <div
        className={`jx-tcr-header${expanded ? ' jx-tcr-header--open' : ''}`}
        role={canExpand ? 'button' : undefined}
        tabIndex={canExpand ? 0 : undefined}
        onClick={onToggle}
        onKeyDown={(e) => { if (canExpand && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); onToggle(); } }}
      >
        {header}
        {canExpand && <span className={`jx-tcr-arrow${expanded ? ' jx-tcr-arrow--open' : ''}`} />}
      </div>
      {subContent}
      {hasBody && (
        <div ref={collapseRef} className={`jx-collapse${expanded ? ' jx-collapse--open' : ''}`}>
          <div className="jx-tcr-body">{body}</div>
        </div>
      )}
    </div>
  );
}

export function ThinkingStepRow({ content, active }: { content: string; active: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const [everExpanded, setEverExpanded] = useState(false);
  const hasContent = !!content.trim();
  return (
    <StepRowShell
      expanded={expanded}
      canExpand={hasContent}
      onToggle={() => { if (!hasContent) return; setEverExpanded(true); setExpanded((v) => !v); }}
      header={<>
        <span className="jx-tcr-status">
          <ToolIcon kind="thinking" className={`jx-tcr-kind${active ? ' jx-tcr-kind--running' : ''}`} />
        </span>
        <span className="jx-tcr-label">
          <ShimmerText text={active ? t('正在思考…') : t('思考')} active={active} className="jx-tcr-prefix" activeClassName="jx-tcr-prefix--shimmer" />
        </span>
      </>}
      hasBody={hasContent}
      body={(expanded || everExpanded) && <div className={`jx-thinkingDetailBody${active ? ' jx-thinkingDetailBody--streaming' : ''}`}>{content}</div>}
    />
  );
}
