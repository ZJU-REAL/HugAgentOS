import { useMemo, useState } from 'react';
import { Code2, Copy, Maximize2 } from 'lucide-react';
import { copyWithFeedback } from '../../../utils/clipboard';
import { cellText, columnFormats, databaseStatement, tableToTsv, type DatabaseTable } from '../../../utils/databaseResult';
import { t, tCtx } from '../../../i18n';

export function DatabaseGrid({ table, maxRows, maxColumns }: { table: DatabaseTable; maxRows?: number; maxColumns?: number }) {
  const formats = useMemo(() => columnFormats(table), [table]);
  const columns = maxColumns ? table.columns.slice(0, maxColumns) : table.columns;
  const rows = maxRows ? table.rows.slice(0, maxRows) : table.rows;
  return (
    <table className="jx-tr-table">
      <thead><tr>{columns.map((name, i) => <th key={i} className={formats[i].numeric ? 'is-num' : undefined}>{name}</th>)}</tr></thead>
      <tbody>
        {rows.map((row, ri) => (
          <tr key={ri}>{columns.map((_, ci) => {
            const text = cellText(row[ci], formats[ci]);
            return <td key={ci} className={formats[ci].numeric ? 'is-num' : undefined} title={text.length > 24 ? text : undefined}>{text}</td>;
          })}</tr>
        ))}
      </tbody>
    </table>
  );
}

interface DatabaseResultProps {
  table: DatabaseTable;
  /** The call's arguments; the statement in them is shown on demand. */
  input?: unknown;
  /** Opens the same result larger; omitted where it already is. */
  onEnlarge?: () => void;
}

/** One database result: a single frame with its size, the SQL on demand, and the rows. */
export function DatabaseResult({ table, input, onEnlarge }: DatabaseResultProps) {
  const [showSql, setShowSql] = useState(false);
  const statement = databaseStatement(input);
  const hasGrid = table.columns.length > 0 && table.rows.length > 0;
  const summary = [
    table.affectedRows !== undefined ? t('影响 {n} 行', { n: table.affectedRows }) : '',
    table.columns.length ? (table.truncated ? t('{n} 行（已截断）', { n: table.rowCount }) : tCtx('db', '{n} 行', { n: table.rowCount })) : '',
    hasGrid ? t('{n} 列', { n: table.columns.length }) : '',
  ].filter(Boolean).join(' · ');
  return (
    <div className="jx-tr-box">
      <div className="jx-tr-boxBar">
        <span className="jx-tr-boxMeta">{summary || t('没有返回数据')}</span>
        <span className="jx-tr-boxActions">
          {statement && <button type="button" className="jx-tr-boxBtn" aria-expanded={showSql} onClick={() => setShowSql((open) => !open)}><Code2 size={14} aria-hidden />SQL</button>}
          {hasGrid && <button type="button" className="jx-tr-boxBtn jx-tr-boxBtn--icon" aria-label={t('复制表格')} title={t('复制表格')} onClick={() => void copyWithFeedback(tableToTsv(table))}><Copy size={14} aria-hidden /></button>}
          {hasGrid && onEnlarge && <button type="button" className="jx-tr-boxBtn jx-tr-boxBtn--icon" aria-label={t('放大查看')} title={t('放大查看')} onClick={onEnlarge}><Maximize2 size={14} aria-hidden /></button>}
        </span>
      </div>
      {showSql && <pre className="jx-tr-sql">{statement}</pre>}
      {hasGrid && <div className={`jx-tr-tableWrap${onEnlarge ? '' : ' jx-tr-tableWrap--tall'}`}><DatabaseGrid table={table} /></div>}
      {table.note && <div className="jx-tr-boxNote">{table.note}</div>}
    </div>
  );
}
