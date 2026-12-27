import type { ReactNode } from 'react';
import { ToolIcon } from '../tool/toolIcons';
import { CitationCardFrame, CitationFields } from './CitationCardParts';
import { DataView } from '../tool/renderers/DataView';
import { DatabaseGrid, DatabaseResult } from '../tool/renderers/DatabaseResult';
import { useCitationToolCall, type CitationOrigin } from '../../hooks/useCitationToolCall';
import { cellText, columnFormats, parseDatabaseResult, type DatabaseTable } from '../../utils/databaseResult';
import { databaseCitationSubject, databaseSourceName, databaseToolSuffix, isStructureTool } from '../../utils/databaseTools';
import { citedRecord, fieldsSummary, previewCitation } from '../../utils/citationPreview';
import type { CitationItem } from '../../types';
import { t, tCtx } from '../../i18n';

const CARD_ROWS = 3;
const CARD_COLUMNS = 3;
const CARD_FIELDS = 5;
/** A lone value up to this length is shown as a figure. */
const FIGURE_CHARS = 20;

/** The cited result; a table list narrows to the one table the citation names. */
function citedTable(citation: CitationItem, output: unknown): DatabaseTable | null {
  const table = parseDatabaseResult(output);
  const index = citation.item_index ?? -1;
  if (!table || index < 0 || !table.rows[index]) return table;
  return { ...table, rows: [table.rows[index]], rowCount: 1, truncated: false };
}

function CardBody({ table }: { table: DatabaseTable }) {
  if (!table.columns.length || !table.rows.length) {
    return <div className="jx-citCard-text">{table.affectedRows !== undefined ? t('影响 {n} 行', { n: table.affectedRows }) : t('没有符合条件的数据')}</div>;
  }
  if (table.rows.length > 1) return <DatabaseGrid table={table} maxRows={CARD_ROWS} maxColumns={CARD_COLUMNS} />;
  const formats = columnFormats(table);
  const values = table.rows[0].map((value, i) => cellText(value, formats[i]));
  if (table.columns.length === 1 && values[0].length <= FIGURE_CHARS) {
    return <div className="jx-citCard-figure"><strong>{values[0]}</strong><span>{table.columns[0]}</span></div>;
  }
  return <CitationFields fields={table.columns.map((name, i) => [name, table.rows[0][i]])} limit={CARD_FIELDS} />;
}

function cardSummary(table: DatabaseTable, isStructure: boolean): string {
  const { rows, rowCount, columns } = table;
  if (!rows.length) return '';
  if (isStructure) return rows.length > CARD_ROWS ? t('前 {n} 个字段，共 {total} 个', { n: CARD_ROWS, total: rowCount }) : t('共 {n} 个字段', { n: rowCount });
  if (rows.length === 1) return fieldsSummary(columns.length, CARD_FIELDS);
  if (table.truncated) return t('{n} 行（已截断）', { n: rowCount });
  return rows.length > CARD_ROWS ? t('前 {n} 行，共 {total} 行', { n: CARD_ROWS, total: rowCount }) : tCtx('db', '{n} 行', { n: rowCount });
}

/** The index an Elasticsearch document came from. */
function documentIndex(record: unknown): string {
  const index = record && typeof record === 'object' ? (record as { _index?: unknown })._index : undefined;
  return typeof index === 'string' ? index : '';
}

/** Hover card of a database citation: a preview of the rows or the document it rests on. */
export function DatabaseCitationCard({ citation, origin, action }: { citation: CitationItem; origin: CitationOrigin | null; action?: ReactNode }) {
  const { tool, loading } = useCitationToolCall(citation, origin);
  const output = tool?.output ?? citation.snippet;
  const table = loading ? null : citedTable(citation, output);
  const { record, preview } = previewCitation(citation, loading || table ? null : output, true);
  const inList = (citation.item_index ?? -1) >= 0;
  // The first column of a table or index list is the name of the one that is cited.
  const named = inList && table?.rows.length === 1 && table.columns.length > 1;
  const cited = named ? String(table.rows[0][0] ?? '') : documentIndex(record);
  const summary = table ? cardSummary(table, isStructureTool(databaseToolSuffix(citation.tool_name))) : fieldsSummary(preview.fields.length, CARD_FIELDS);
  return (
    <CitationCardFrame icon={<ToolIcon kind="database" className="jx-citCard-icon" />} source={databaseSourceName(citation.tool_name)}
      meta={cited || databaseCitationSubject(citation, tool?.input)} title={preview.title} text={preview.text} loading={loading} footer={summary} action={action}>
      {table && <CardBody table={named ? { ...table, columns: table.columns.slice(1), rows: [table.rows[0].slice(1)] } : table} />}
      {preview.fields.length > 0 && <CitationFields fields={preview.fields} limit={CARD_FIELDS} />}
    </CitationCardFrame>
  );
}

/** Everything behind a database citation, for the detail dialog. */
export function DatabaseCitationDetail({ citation, origin }: { citation: CitationItem; origin: CitationOrigin | null }) {
  const { tool, loading } = useCitationToolCall(citation, origin);
  if (loading) return <div className="jx-tr-empty" role="status">{t('正在加载结果…')}</div>;
  const output = tool?.output ?? citation.snippet;
  const table = citedTable(citation, output);
  if (table) return <DatabaseResult table={table} input={tool?.input} />;
  return <DataView value={citedRecord(citation, output)} maxHeight={520} />;
}
