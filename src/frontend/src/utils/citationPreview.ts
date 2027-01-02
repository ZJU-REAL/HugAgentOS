import type { CitationItem } from '../types/workspace';
import { coerceToolOutput } from './mcpResult';
import { t } from '../i18n';

/**
 * Turns whatever a tool returned into the few things a citation card shows: a title, some
 * readable text, or the main fields. Never raw JSON and never an internal tool name.
 */
export interface CitationPreview {
  title: string;
  /** Section heading the cited passage starts with. */
  heading: string;
  text: string;
  /** Site or publication named inside the passage. */
  source: string;
  date: string;
  fields: Array<[name: string, value: unknown]>;
}

type Dict = Record<string, unknown>;
const isDict = (value: unknown): value is Dict => !!value && typeof value === 'object' && !Array.isArray(value);

const EMPTY: CitationPreview = { title: '', heading: '', text: '', source: '', date: '', fields: [] };
/** How deep a result is searched for the cited entry. */
const SEARCH_DEPTH = 4;
/** Values longer than this say little on one line, so they come after the short ones. */
const LONG_VALUE_CHARS = 60;
/** Page chrome (menus, "subscribe") sits before the first line this long. */
const BODY_LINE_CHARS = 24;
/** Lines at the top of a passage that may carry its source, author and date. */
const BYLINE_LINES = 4;
const BYLINE_CHARS = 60;

const TITLE_KEY = /^(title|name|filename|file_name|document_name|标题|名称|文件名称|企业名称|产品名称)$|_title$/i;
const TEXT_KEYS = ['content', '文件内容', 'result', 'preview', 'text', 'snippet', '摘要', 'summary', 'description', 'abstract', 'context', 'note', 'hint', 'error'];
/** Bookkeeping of the platform and the retrievers. */
const HIDDEN_KEYS = new Set(['cite_id', 'score', '_score', 'token', 'tokens', 'ok']);
const ID_KEY = /(^|_)(id|ids|uid|uuid|sha256)$/i;
const HAS_TIME = /\d{1,2}:\d{2}/;
const DATE = /(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?/;

const looksLikeJson = (text: string) => /^\s*[[{]/.test(text);

/** Backend title of a result it has no name for: `<tool> 结果` (core/agent/citations/extraction.py). */
export function hasPlaceholderTitle(citation: CitationItem): boolean {
  const title = (citation.title || '').trim();
  return !title || title === `${citation.tool_name} 结果`;
}

function parsed(output: unknown): unknown {
  const value = coerceToolOutput(output);
  // Some results are wrapped once more as `{"result": "<json>"}`.
  if (isDict(value) && typeof value.result === 'string' && looksLikeJson(value.result)) {
    try { return JSON.parse(value.result); } catch { return value.result; }
  }
  return value;
}

function findById(value: unknown, id: string, depth: number): Dict | null {
  if (depth > SEARCH_DEPTH || !value || typeof value !== 'object') return null;
  if (isDict(value) && value.cite_id === id) return value;
  for (const child of Object.values(value)) {
    const hit = findById(child, id, depth + 1);
    if (hit) return hit;
  }
  return null;
}

/** The entry of a tool result a citation names; the whole result when it cites all of it. */
export function citedRecord(citation: CitationItem, output: unknown): unknown {
  const value = parsed(output);
  const index = citation.item_index ?? -1;
  if (index < 0 || !value || typeof value !== 'object') return value;
  const byId = findById(value, citation.id, 0);
  if (byId) return byId;
  const lists = (Array.isArray(value) ? [value] : Object.values(value)).filter((item): item is Dict[] => Array.isArray(item) && item.length > 0 && item.every(isDict));
  return lists.length === 1 && lists[0][index] ? lists[0][index] : value;
}

/** Markdown and wiki markup down to the words; table rules disappear and cells are spaced apart. */
function plainLine(line: string): string {
  return line
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[\[(?:[^\]|]*\|)?([^\]]*)\]\]/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+)/, '')
    .replace(/\*\*|__|`/g, '')
    .replace(/<[a-z/][^>]*>/gi, ' ')
    .replace(/^\s*\|?[\s:|-]+\|?\s*$/, '')
    .replace(/^\s*\||\|\s*$/g, '')
    .replace(/\s*\|\s*/g, '  ')
    .trim();
}

const bare = (text: string) => text.replace(/[\s\p{P}\p{S}]/gu, '').toLowerCase();

function isoDate(text: string): string {
  const match = DATE.exec(text);
  return match ? `${match[1]}-${match[2].padStart(2, '0')}-${match[3].padStart(2, '0')}` : '';
}

/** Is this line only about where the passage comes from? Dated sentences are not. */
function isByline(line: string): boolean {
  if (line.length > BYLINE_CHARS) return false;
  if (/^(来源|作者|编辑|责编|责任编辑|记者|发布时间|发布日期|时间|日期)\s*[:：]/.test(line)) return true;
  const rest = line.replace(DATE, '').replace(HAS_TIME, '').replace(/[:\d\s]/g, '');
  return DATE.test(line) && line.search(DATE) === 0 && (!rest || /^来源[:：]?/.test(rest));
}

/** Reads a passage: its repeated title, byline and markup go, what is left is the text. */
export function readPassage(passage: string, title = ''): Pick<CitationPreview, 'heading' | 'text' | 'source' | 'date'> {
  const result = { heading: '', text: '', source: '', date: '' };
  const lines = passage.split(/\r?\n/).map((raw) => ({ heading: /^\s*#{1,6}\s/.test(raw), text: plainLine(raw) })).filter((line) => line.text);
  const wanted = bare(title);
  let seen = 0;
  while (lines.length && seen < BYLINE_LINES) {
    const line = lines[0];
    if (wanted && bare(line.text) === wanted) lines.shift();
    else if (isByline(line.text)) {
      result.date ||= isoDate(line.text);
      result.source ||= /来源\s*[:：]\s*(\S+)/.exec(line.text)?.[1] ?? '';
      lines.shift();
    } else break;
    seen += 1;
  }
  if (lines.length > 1 && lines[0].heading) result.heading = lines.shift()!.text;
  result.text = lines.map((line) => line.text).join(' ').replace(/ {3,}/g, '  ');
  return result;
}

/** A fetched page starts with its title and menus; skip to the first real sentence. */
export function readPage(page: string, title = ''): string {
  const lines = page.split(/\r?\n/).map(plainLine).filter(Boolean);
  const wanted = bare(title);
  const start = lines.findIndex((line) => line.length >= BODY_LINE_CHARS && (!wanted || !(bare(line).startsWith(wanted) || wanted.startsWith(bare(line)))));
  return start < 0 ? lines.filter((line) => bare(line) !== wanted).join(' ') : lines.slice(start).join(' ');
}

const isScalar = (value: unknown) => typeof value === 'number' || typeof value === 'boolean' || (typeof value === 'string' && !!value.trim());

function scalarFields(record: Dict, skip: Set<string>): Array<[string, unknown]> {
  const own = Object.entries(record).filter(([key, value]) => isScalar(value) && !HIDDEN_KEYS.has(key) && !skip.has(key));
  // A result made of sections (`{"audit": {"total": 27}}`) says something only one level down.
  const nested = own.length > 1 ? [] : Object.entries(record).filter(([key]) => !skip.has(key)).flatMap(([key, value]) => (isDict(value)
    ? Object.entries(value).filter(([name, item]) => isScalar(item) && !HIDDEN_KEYS.has(name)).map(([name, item]): [string, unknown] => [`${key}.${name}`, item]) : []));
  const rank = ([key, value]: [string, unknown]) => (ID_KEY.test(key) ? 2 : String(value).length > LONG_VALUE_CHARS ? 1 : 0);
  return [...own, ...nested].map((field, index) => ({ field, index }))
    .sort((a, b) => rank(a.field) - rank(b.field) || a.index - b.index).map(({ field }) => field);
}

/** What a record is about. `preferFields` is for data rows, where the fields matter more than one long text. */
export function previewRecord(record: unknown, preferFields = false): CitationPreview {
  if (typeof record === 'string') return looksLikeJson(record) ? { ...EMPTY, ...cutText(record) } : { ...EMPTY, ...readPassage(record) };
  if (!isDict(record)) return EMPTY;
  const data = isDict(record._source) ? record._source : record;
  const titleKey = Object.keys(data).find((key) => TITLE_KEY.test(key) && typeof data[key] === 'string' && !!(data[key] as string).trim());
  const title = titleKey ? String(data[titleKey]).trim() : '';
  const fields = scalarFields(data, new Set(titleKey ? [titleKey] : []));
  const textKey = TEXT_KEYS.find((key) => typeof data[key] === 'string' && !!(data[key] as string).trim());
  if (textKey && !(preferFields && fields.length > 1)) return { ...EMPTY, title, ...readPassage(String(data[textKey]), title) };
  return { ...EMPTY, title, fields };
}

/** Long results are stored cut off, mid-JSON; the complete strings and numbers in them can still be read. */
function cutText(snippet: string): Partial<CitationPreview> {
  const [, document] = snippet.split('"_source"');
  const json = document ?? snippet;
  const decode = (raw: string) => { try { return JSON.parse(raw) as unknown; } catch { return ''; } };
  const open = (keys: string) => {
    const match = new RegExp(`"(?:${keys})":\\s*"((?:[^"\\\\]|\\\\.)*)`).exec(json);
    return match ? String(decode(`"${match[1]}"`)) : '';
  };
  // A key that comes back belongs to several entries; mixing them would state something untrue.
  const names = [...json.matchAll(/"([^"\\]+)":/g)].map((match) => match[1]);
  if (new Set(names).size < names.length) return {};
  const title = open('(?:\\w+_)?title|name|filename|file_name');
  const passage = readPassage(open('content|result|preview|text|context'), title);
  if (passage.text) return { title, ...passage };
  const pairs = [...json.matchAll(/"([^"\\]+)":\s*("(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?)\s*[,}]/g)].map((match) => [match[1], decode(match[2])]);
  return { title, fields: scalarFields(Object.fromEntries(pairs) as Dict, new Set(pairs.map(([key]) => String(key)).filter((key) => TITLE_KEY.test(key)))) };
}

/** The cited entry and what a card says about it. */
export function previewCitation(citation: CitationItem, output: unknown, preferFields = false): { record: unknown; preview: CitationPreview } {
  const record = citedRecord(citation, output);
  // A cut-off list only shows its first entry; for any other one, say nothing rather than the wrong thing.
  const unreadable = typeof record === 'string' && looksLikeJson(record) && (citation.item_index ?? -1) > 0;
  return { record, preview: unreadable ? EMPTY : previewRecord(record, preferFields) };
}

/** Footer of a card that shows only some of the fields. */
export function fieldsSummary(total: number, limit: number): string {
  return total > limit ? t('前 {n} 个字段，共 {total} 个', { n: limit, total }) : '';
}
