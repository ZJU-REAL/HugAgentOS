import type { ReactNode } from 'react';
import { cellText, columnFormats } from '../../utils/databaseResult';
import { t } from '../../i18n';

const TEXT_CHARS = 160;

/** Name and value pairs, formatted like a database row. */
export function CitationFields({ fields, limit }: { fields: Array<[name: string, value: unknown]>; limit: number }) {
  const row = fields.slice(0, limit);
  const formats = columnFormats({ columns: row.map(([name]) => name), rows: [row.map(([, value]) => value)], rowCount: 1, truncated: false });
  return (
    <dl className="jx-citCard-fields">
      {row.map(([name, value], i) => <div key={name}><dt title={name}>{name}</dt><dd>{cellText(value, formats[i])}</dd></div>)}
    </dl>
  );
}

interface CitationCardFrameProps {
  icon: ReactNode;
  source: string;
  meta?: string;
  title?: string;
  heading?: string;
  text?: string;
  loading?: boolean;
  footer?: string;
  action?: ReactNode;
  children?: ReactNode;
}

/** The one layout of a citation card: where it comes from, what it says, and how to open it. */
export function CitationCardFrame({ icon, source, meta, title, heading, text, loading, footer, action, children }: CitationCardFrameProps) {
  return (
    <>
      <div className="jx-citCard-head">
        {icon}
        <span className="jx-citCard-source">{source}</span>
        {meta && <span className="jx-citCard-meta">{meta}</span>}
      </div>
      {title && <div className="jx-citCard-title">{title}</div>}
      {heading && <div className="jx-citCard-title">{heading}</div>}
      {loading && <div className="jx-citCard-text" role="status">{t('正在加载结果…')}</div>}
      {children}
      {text && <div className="jx-citCard-text">{text.length > TEXT_CHARS ? `${text.slice(0, TEXT_CHARS)}…` : text}</div>}
      {(footer || action) && <div className="jx-citCard-foot"><span className="jx-citCard-domain">{footer}</span>{action}</div>}
    </>
  );
}
