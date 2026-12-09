import { usePublicMediaUrl } from '../../hooks/usePublicMediaUrl';
import { useEffect, useMemo, useState } from 'react';
import { t } from '../../i18n';
import type { ResourceItem } from '../../types';
import { authFetch } from '../../api';
import { DockButton, DockGroup, DockSlot, ViewerLoading, ViewerMessage } from './viewer';
import {
  PreviewFileTooLargeError,
  formatPreviewBytes,
  getPreviewLimitBytes,
  readLimitedArrayBuffer,
  readLimitedText,
} from '../../utils/filePreviewSafety';

import { buildRawUrl } from './filePreviewUrls';
import { fileExtension } from '../../utils/filePreviewKind';
import { MarkdownHtml } from '../common/MarkdownHtml';

// ─── small async-text hook ─────────────────────────────────────────

function useFetchText(item: ResourceItem, maxBytes: number) {
  const url = buildRawUrl(item, true);
  const [state, setState] = useState<{ text: string | null; err: string | null; loading: boolean }>({
    text: null,
    err: null,
    loading: true,
  });
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    if (!url) {
      void Promise.resolve().then(() => {
        if (!cancelled) setState({ text: null, err: t('缺少下载地址'), loading: false });
      });
      return () => {
        cancelled = true;
        controller.abort();
      };
    }
    authFetch(url, { signal: controller.signal })
      .then(async (resp) => {
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        return readLimitedText(resp, maxBytes);
      })
      .then((text) => {
        if (!cancelled) setState({ text, err: null, loading: false });
      })
      .catch((e) => {
        if (!cancelled) {
          const err = e instanceof PreviewFileTooLargeError
            ? t('文件超过 {limit}，不支持在线预览', {
                limit: formatPreviewBytes(e.limitBytes),
              })
            : String(e?.message || e);
          setState({ text: null, err, loading: false });
        }
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [maxBytes, url]);
  return state;
}

// ─── viewer leaves ─────────────────────────────────────────────────

export function ImageViewer({ src, name }: { src: string; name: string }) {
  const media = usePublicMediaUrl(src);
  if (media.error) return <ViewerMessage text={media.error} reload />;
  if (!media.url) return <ViewerLoading />;
  return (
    <div className="jx-preview-image">
      <img src={media.url} alt={name} />
    </div>
  );
}

export function FrameViewer({ src }: { src: string }) {
  // iframe forbids transform: after onLoad, only ramp opacity to full (CSS .is-loaded)
  const [loaded, setLoaded] = useState(false);
  const media = usePublicMediaUrl(src);
  if (media.error) return <ViewerMessage text={media.error} reload />;
  if (!media.url) return <ViewerLoading />;
  return (
    <iframe
      className={`jx-preview-frame${loaded ? ' is-loaded' : ''}`}
      src={media.url}
      title={t('文件预览')}
      onLoad={() => setLoaded(true)}
    />
  );
}

export function TextViewer({ item, maxBytes }: { item: ResourceItem; maxBytes: number }) {
  const { text, err, loading } = useFetchText(item, maxBytes);
  if (loading) return <ViewerLoading />;
  if (err) return <ViewerMessage text={err} reload />;
  return <pre className="jx-preview-text">{text}</pre>;
}

export function JsonViewer({ item, maxBytes }: { item: ResourceItem; maxBytes: number }) {
  const { text, err, loading } = useFetchText(item, maxBytes);
  const pretty = useMemo(() => {
    if (!text) return '';
    try {
      return JSON.stringify(JSON.parse(text), null, 2);
    } catch {
      return text;
    }
  }, [text]);
  if (loading) return <ViewerLoading />;
  if (err) return <ViewerMessage text={err} reload />;
  return <pre className="jx-preview-text">{pretty}</pre>;
}

export function MarkdownViewer({ item, maxBytes }: { item: ResourceItem; maxBytes: number }) {
  const { text, err, loading } = useFetchText(item, maxBytes);
  if (loading) return <ViewerLoading />;
  if (err) return <ViewerMessage text={err} reload />;
  return (
    <MarkdownHtml
      className="jx-preview-md jx-md"
      markdown={text || ''}
    />
  );
}

const MAX_TABLE_PREVIEW_ROWS = 200;
const MAX_TABLE_PREVIEW_COLUMNS = 50;

function parseCsv(text: string, sep: string): { rows: string[][]; truncated: boolean } {
  const rows: string[][] = [];
  let cur: string[] = [];
  let field = '';
  let inQuotes = false;
  let truncated = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          field += '"';
          i++;
          continue;
        }
        inQuotes = false;
        continue;
      }
      field += ch;
      continue;
    }
    if (ch === '"') {
      inQuotes = true;
      continue;
    }
    if (ch === sep) {
      if (cur.length < MAX_TABLE_PREVIEW_COLUMNS) cur.push(field);
      else truncated = true;
      field = '';
      continue;
    }
    if (ch === '\r') continue;
    if (ch === '\n') {
      if (cur.length < MAX_TABLE_PREVIEW_COLUMNS) cur.push(field);
      else truncated = true;
      rows.push(cur);
      if (rows.length >= MAX_TABLE_PREVIEW_ROWS) {
        truncated = i < text.length - 1;
        break;
      }
      cur = [];
      field = '';
      continue;
    }
    field += ch;
  }
  if (rows.length < MAX_TABLE_PREVIEW_ROWS && (field !== '' || cur.length > 0)) {
    if (cur.length < MAX_TABLE_PREVIEW_COLUMNS) cur.push(field);
    else truncated = true;
    rows.push(cur);
  }
  return { rows, truncated };
}

export function CsvTable({ text, name }: { text: string; name: string }) {
  const { rows, truncated } = useMemo(() => parseCsv(text, fileExtension(name) === 'tsv' ? '\t' : ','), [text, name]);
  if (!rows.length) return <ViewerMessage text={t('文件为空')} />;
  return <><PreviewTable rows={rows} header /><TruncatedNote shown={truncated} /></>;
}

export function CsvViewer({ item, maxBytes }: { item: ResourceItem; maxBytes: number }) {
  const { text, err, loading } = useFetchText(item, maxBytes);
  if (loading) return <ViewerLoading />;
  if (err) return <ViewerMessage text={err} reload />;
  return <CsvTable text={text || ''} name={item.name} />;
}

export function XlsxViewer({ item }: { item: ResourceItem }) {
  const url = buildRawUrl(item, true);
  const [state, setState] = useState<{
    loading: boolean;
    err: string | null;
    sheets: { name: string; rows: string[][]; truncated: boolean }[];
    active: string;
  }>({ loading: true, err: null, sheets: [], active: '' });
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    (async () => {
      try {
        if (!url) throw new Error(t('缺少下载地址'));
        const resp = await authFetch(url, { signal: controller.signal });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const maxBytes = getPreviewLimitBytes('xlsx') ?? Number.MAX_SAFE_INTEGER;
        const buf = await readLimitedArrayBuffer(resp, maxBytes);
        const XLSX = await import('xlsx');
        const wb = XLSX.read(buf, { type: 'array' });
        const sheets = wb.SheetNames.map((name) => {
          const worksheet = wb.Sheets[name];
          const sparseRows = new Map<number, Map<number, string>>();
          let maxRow = -1;
          let maxColumn = -1;
          let truncated = false;
          let visitedCells = 0;

          if (worksheet) {
            for (const address in worksheet) {
              if (!Object.prototype.hasOwnProperty.call(worksheet, address) || address[0] === '!') continue;
              visitedCells += 1;
              if (visitedCells > 100_000) {
                truncated = true;
                break;
              }
              const position = XLSX.utils.decode_cell(address);
              if (position.r >= MAX_TABLE_PREVIEW_ROWS || position.c >= MAX_TABLE_PREVIEW_COLUMNS) {
                truncated = true;
                continue;
              }
              const cell = worksheet[address];
              if (!cell) continue;
              if (!sparseRows.has(position.r)) sparseRows.set(position.r, new Map());
              sparseRows.get(position.r)?.set(position.c, cell.w ?? String(cell.v ?? ''));
              maxRow = Math.max(maxRow, position.r);
              maxColumn = Math.max(maxColumn, position.c);
            }
          }

          const rows = Array.from({ length: maxRow + 1 }, (_, rowIndex) => (
            Array.from({ length: maxColumn + 1 }, (_, columnIndex) => (
              sparseRows.get(rowIndex)?.get(columnIndex) || ''
            ))
          ));
          return { name, rows, truncated };
        });
        if (!cancelled) {
          setState({
            loading: false,
            err: null,
            sheets,
            active: sheets[0]?.name || '',
          });
        }
      } catch (e) {
        if (!cancelled) {
          const message = e instanceof PreviewFileTooLargeError
            ? t('文件超过 {limit}，不支持在线预览', {
                limit: formatPreviewBytes(e.limitBytes),
              })
            : String((e as Error)?.message || e);
          setState({
            loading: false,
            err: message,
            sheets: [],
            active: '',
          });
        }
      }
    })();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [url]);
  if (state.loading) return <ViewerLoading />;
  if (state.err) return <ViewerMessage text={state.err} reload />;
  if (state.sheets.length === 0) return <ViewerMessage text={t('表格为空')} />;
  const activeSheet = state.sheets.find((s) => s.name === state.active);
  return <>
    <PreviewTable rows={activeSheet?.rows || []} />
    {state.sheets.length > 1 && <DockSlot><DockGroup label={t('工作表')}>
      {state.sheets.map(sheet => <DockButton key={sheet.name} active={state.active === sheet.name}
        onClick={() => setState(previous => ({ ...previous, active: sheet.name }))}>{sheet.name}</DockButton>)}
    </DockGroup></DockSlot>}
    <TruncatedNote shown={!!activeSheet?.truncated} />
  </>;
}

/** Spreadsheet-like grid: column letters, row numbers, numbers to the right. */
function PreviewTable({ rows, header = false }: { rows: string[][]; header?: boolean }) {
  const columns = Math.max(1, ...rows.map(row => row.length));
  return <div className="jx-preview-grid" tabIndex={0}>
    <table>
      <thead><tr><th />{Array.from({ length: columns }, (_, index) =>
        <th key={index} scope="col">{(index >= 26 ? String.fromCharCode(64 + Math.floor(index / 26)) : '') + String.fromCharCode(65 + index % 26)}</th>)}</tr></thead>
      <tbody>{rows.map((row, rowIndex) => <tr key={rowIndex} className={header && rowIndex === 0 ? 'is-header' : undefined}>
        <th scope="row">{rowIndex + 1}</th>
        {Array.from({ length: columns }, (_, index) => <td key={index} className={/^[-−+]?[\d,.]+%?$/.test(row[index] || '') ? 'is-number' : undefined}>{row[index]}</td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}

function TruncatedNote({ shown }: { shown: boolean }) {
  return shown ? <DockSlot><DockGroup><span className="jx-dock-note">
    {t('只显示前 {rows} 行、{columns} 列', { rows: MAX_TABLE_PREVIEW_ROWS, columns: MAX_TABLE_PREVIEW_COLUMNS })}
  </span></DockGroup></DockSlot> : null;
}
