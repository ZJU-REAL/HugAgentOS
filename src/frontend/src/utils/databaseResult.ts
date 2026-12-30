import { t } from '../i18n';

/**
 * What a database MCP tool returned, as one table: query rows, a table list and a table's
 * columns all read the same way. Shapes come from features/datasources/engines on the backend.
 */
export interface DatabaseTable {
  columns: string[];
  rows: unknown[][];
  /** Rows the tool returned; more may exist when `truncated`. */
  rowCount: number;
  truncated: boolean;
  note?: string;
  affectedRows?: number;
}

const isRecord = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const isRecordList = (value: unknown): value is Array<Record<string, unknown>> => Array.isArray(value) && value.every(isRecord);

function parseJson(value: unknown): unknown {
  let raw = value;
  if (Array.isArray(raw) && raw.length && raw.every((block) => isRecord(block) && typeof block.text === 'string')) {
    raw = raw.map((block) => (block as { text: string }).text).join('');
  }
  if (typeof raw !== 'string') return raw;
  try { return JSON.parse(raw); } catch { return null; }
}

/** Fixed columns for metadata lists; a column no row fills in is left out. */
function metadataTable(items: Array<Record<string, unknown>>, fields: Array<[label: string, key: string]>, truncated = false): DatabaseTable {
  const used = fields.filter(([, key]) => items.some((item) => item[key] != null && item[key] !== ''));
  return {
    columns: used.map(([label]) => label),
    rows: items.map((item) => used.map(([, key]) => item[key])),
    rowCount: items.length,
    truncated,
  };
}

export function parseDatabaseResult(output: unknown): DatabaseTable | null {
  const value = parseJson(output);
  if (!isRecord(value)) return null;
  if (isRecordList(value.tables)) {
    return metadataTable(value.tables, [[t('表名'), 'name'], [t('说明'), 'comment'], [t('约行数'), 'row_estimate']], value.truncated === true);
  }
  if (typeof value.table === 'string' && isRecordList(value.columns)) {
    return metadataTable(value.columns, [[t('字段'), 'name'], [t('类型'), 'type'], [t('说明'), 'comment']]);
  }
  // Elasticsearch: the index list, and each index's fields.
  if (isRecordList(value.indices)) {
    return metadataTable(value.indices, [[t('索引'), 'index'], [t('文档数'), 'docs'], [t('大小'), 'size']], value.truncated === true);
  }
  if (isRecord(value.indices)) {
    const mappings = Object.entries(value.indices).filter((entry): entry is [string, Array<Record<string, unknown>>] => isRecordList(entry[1]));
    const fields: Array<[string, string]> = [[t('字段'), 'field'], [t('类型'), 'type']];
    return metadataTable(mappings.flatMap(([index, items]) => items.map((item) => ({ ...item, index }))),
      mappings.length > 1 ? [[t('索引'), 'index'], ...fields] : fields);
  }
  // A result saved to a sandbox file (`save_as`) carries its path and first rows only.
  if (typeof value.path === 'string' && Array.isArray(value.columns) && Array.isArray(value.preview) && value.preview.every(Array.isArray)) {
    return {
      columns: value.columns.map(String),
      rows: value.preview as unknown[][],
      rowCount: typeof value.row_count === 'number' ? value.row_count : value.preview.length,
      truncated: value.truncated === true,
      note: t('已存到沙盒文件 {path}，这里只显示前几行', { path: value.path }),
    };
  }
  if (!Array.isArray(value.columns) || !Array.isArray(value.rows) || !value.rows.every(Array.isArray)) return null;
  return {
    columns: value.columns.map(String),
    rows: value.rows as unknown[][],
    rowCount: typeof value.row_count === 'number' ? value.row_count : value.rows.length,
    truncated: value.truncated === true,
    note: typeof value.note === 'string' ? value.note : undefined,
    affectedRows: typeof value.affected_rows === 'number' ? value.affected_rows : undefined,
  };
}

/** Numbers that name something (ids, codes, years, phone numbers) must not be grouped into thousands. */
const IDENTIFIER_COLUMN = /(^|[_\s.])(id|no|code|year|month|day|date|time|phone|mobile|zip|key|uid|ym|ymd|yyyymm(dd)?)$|[a-z](Id|ID|No|Code|Year)$|(编号|编码|代码|单号|序号|年|年份|年度|月份|日期|电话|手机号)$/i;
/** The backend sends exact decimals as strings; whole-number strings stay text (they are usually codes). */
const DECIMAL_TEXT = /^-?\d+\.\d+$/;

const isNumeric = (value: unknown) => typeof value === 'number' || (typeof value === 'string' && DECIMAL_TEXT.test(value));

export interface ColumnFormat { numeric: boolean; grouped: boolean; }

export function columnFormats(table: DatabaseTable): ColumnFormat[] {
  return table.columns.map((name, index) => {
    const values = table.rows.map((row) => row[index]).filter((value) => value != null);
    const numeric = values.length > 0 && values.every(isNumeric);
    return { numeric, grouped: numeric && !IDENTIFIER_COLUMN.test(name) };
  });
}

export function cellText(value: unknown, format?: ColumnFormat): string {
  if (value == null || value === '') return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  const text = String(value);
  if (!format?.grouped || !/^-?\d+(\.\d+)?$/.test(text)) return text;
  // Group the digits as text: going through a float would round exact decimals.
  const [whole, fraction] = text.split('.');
  return whole.replace(/\B(?=(\d{3})+$)/g, ',') + (fraction ? `.${fraction}` : '');
}

/** Tab-separated raw values, for pasting into a spreadsheet. */
export function tableToTsv(table: DatabaseTable): string {
  const cell = (value: unknown) => (value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value)).replace(/[\t\r\n]+/g, ' ');
  return [table.columns, ...table.rows].map((row) => row.map(cell).join('\t')).join('\n');
}

/** The statement a call ran, when it ran one. */
export function databaseStatement(input: unknown): string {
  const value = isRecord(input) ? input.sql ?? input.query : undefined;
  return typeof value === 'string' ? value.trim() : '';
}
