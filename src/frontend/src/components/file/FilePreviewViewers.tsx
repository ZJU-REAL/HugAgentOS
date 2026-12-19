import { useEffect, useMemo, useState } from 'react';
import { usePublicMediaUrl } from '../../hooks/usePublicMediaUrl';
import { t } from '../../i18n';
import type { ResourceItem } from '../../types';
import { authFetch } from '../../api';
import { DockButton, DockGroup, DockSlot, ViewerLoading, ViewerMessage } from './viewer';
import { PreviewFileTooLargeError, formatPreviewBytes, getPreviewLimitBytes, readLimitedArrayBuffer, readLimitedText } from '../../utils/filePreviewSafety';
import { buildRawUrl } from './filePreviewUrls';
import { fileExtension } from '../../utils/filePreviewKind';
import { MarkdownHtml } from '../common/MarkdownHtml';

const MAX_TABLE_PREVIEW_ROWS = 200;
const MAX_TABLE_PREVIEW_COLUMNS = 50;

const previewErr = (e: unknown) => (e instanceof PreviewFileTooLargeError
  ? t('文件超过 {limit}，不支持在线预览', { limit: formatPreviewBytes(e.limitBytes) })
  : String((e as Error)?.message || e));

function useFetchText(item: ResourceItem, maxBytes: number) {
  const url = buildRawUrl(item, true);
  const [state, setState] = useState<{ text: string | null; err: string | null; loading: boolean }>({ text: null, err: null, loading: true });
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    (async () => {
      if (!url) throw new Error(t('缺少下载地址'));
      const resp = await authFetch(url, { signal: controller.signal });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const text = await readLimitedText(resp, maxBytes);
      if (!cancelled) setState({ text, err: null, loading: false });
    })().catch((e) => { if (!cancelled) setState({ text: null, err: previewErr(e), loading: false }); });
    return () => { cancelled = true; controller.abort(); };
  }, [maxBytes, url]);
  return state;
}

export function ImageViewer({ src, name }: { src: string; name: string }) {
  const media = usePublicMediaUrl(src);
  if (media.error) return <ViewerMessage text={media.error} reload />;
  if (!media.url) return <ViewerLoading />;
  return <div className="jx-preview-image"><img src={media.url} alt={name} /></div>;
}

export function FrameViewer({ src }: { src: string }) {
  const [loaded, setLoaded] = useState(false);
  const media = usePublicMediaUrl(src);
  if (media.error) return <ViewerMessage text={media.error} reload />;
  if (!media.url) return <ViewerLoading />;
  return <iframe className={`jx-preview-frame${loaded ? ' is-loaded' : ''}`} src={media.url} title={t('文件预览')} onLoad={() => setLoaded(true)} />;
}

export function TextViewer({ item, maxBytes }: { item: ResourceItem; maxBytes: number }) {
  const { text, err, loading } = useFetchText(item, maxBytes);
  return loading ? <ViewerLoading /> : err ? <ViewerMessage text={err} reload /> : <pre className="jx-preview-text">{text}</pre>;
}

export function JsonViewer({ item, maxBytes }: { item: ResourceItem; maxBytes: number }) {
  const { text, err, loading } = useFetchText(item, maxBytes);
  const pretty = useMemo(() => {
    if (!text) return '';
    try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; }
  }, [text]);
  return loading ? <ViewerLoading /> : err ? <ViewerMessage text={err} reload /> : <pre className="jx-preview-text">{pretty}</pre>;
}

export function MarkdownViewer({ item, maxBytes }: { item: ResourceItem; maxBytes: number }) {
  const { text, err, loading } = useFetchText(item, maxBytes);
  return loading ? <ViewerLoading /> : err ? <ViewerMessage text={err} reload /> : <MarkdownHtml className="jx-preview-md jx-md" markdown={text || ''} />;
}

function parseCsv(text: string, sep: string): { rows: string[][]; truncated: boolean } {
  const rows: string[][] = [];
  let cur: string[] = [], field = '', inQuotes = false, truncated = false;
  const pushCell = () => { if (cur.length < MAX_TABLE_PREVIEW_COLUMNS) cur.push(field); else truncated = true; field = ''; };
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') { if (text[i + 1] === '"') { field += '"'; i++; } else inQuotes = false; } else field += ch;
    } else if (ch === '"') inQuotes = true;
    else if (ch === sep) pushCell();
    else if (ch === '\r') continue;
    else if (ch === '\n') {
      pushCell(); rows.push(cur); cur = [];
      if (rows.length >= MAX_TABLE_PREVIEW_ROWS) { truncated = i < text.length - 1; break; }
    } else field += ch;
  }
  if (rows.length < MAX_TABLE_PREVIEW_ROWS && (field !== '' || cur.length > 0)) { pushCell(); rows.push(cur); }
  return { rows, truncated };
}

export function CsvTable({ text, name }: { text: string; name: string }) {
  const { rows, truncated } = useMemo(() => parseCsv(text, fileExtension(name) === 'tsv' ? '\t' : ','), [text, name]);
  if (!rows.length) return <ViewerMessage text={t('文件为空')} />;
  return <><PreviewTable rows={rows} header /><TruncatedNote shown={truncated} /></>;
}

export function CsvViewer({ item, maxBytes }: { item: ResourceItem; maxBytes: number }) {
  const { text, err, loading } = useFetchText(item, maxBytes);
  return loading ? <ViewerLoading /> : err ? <ViewerMessage text={err} reload /> : <CsvTable text={text || ''} name={item.name} />;
}

export function XlsxViewer({ item }: { item: ResourceItem }) {
  const url = buildRawUrl(item, true);
  const [state, setState] = useState<{ loading: boolean; err: string | null; sheets: { name: string; rows: string[][]; truncated: boolean }[]; active: string }>({ loading: true, err: null, sheets: [], active: '' });
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    (async () => {
      try {
        if (!url) throw new Error(t('缺少下载地址'));
        const resp = await authFetch(url, { signal: controller.signal });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const buf = await readLimitedArrayBuffer(resp, getPreviewLimitBytes('xlsx') ?? Number.MAX_SAFE_INTEGER);
        const XLSX = await import('xlsx');
        const wb = XLSX.read(buf, { type: 'array' });
        const sheets = wb.SheetNames.map((name) => {
          const ws = wb.Sheets[name];
          const sparseRows = new Map<number, Map<number, string>>();
          let maxRow = -1, maxCol = -1, truncated = false, visited = 0;
          if (ws) {
            for (const address in ws) {
              if (!Object.prototype.hasOwnProperty.call(ws, address) || address[0] === '!') continue;
              if (++visited > 100_000) { truncated = true; break; }
              const pos = XLSX.utils.decode_cell(address);
              if (pos.r >= MAX_TABLE_PREVIEW_ROWS || pos.c >= MAX_TABLE_PREVIEW_COLUMNS) { truncated = true; continue; }
              const cell = ws[address];
              if (!cell) continue;
              (sparseRows.get(pos.r) ?? sparseRows.set(pos.r, new Map()).get(pos.r)!).set(pos.c, cell.w ?? String(cell.v ?? ''));
              maxRow = Math.max(maxRow, pos.r); maxCol = Math.max(maxCol, pos.c);
            }
          }
          const rows = Array.from({ length: maxRow + 1 }, (_, r) => Array.from({ length: maxCol + 1 }, (_, c) => sparseRows.get(r)?.get(c) || ''));
          return { name, rows, truncated };
        });
        if (!cancelled) setState({ loading: false, err: null, sheets, active: sheets[0]?.name || '' });
      } catch (e) { if (!cancelled) setState({ loading: false, err: previewErr(e), sheets: [], active: '' }); }
    })();
    return () => { cancelled = true; controller.abort(); };
  }, [url]);
  if (state.loading) return <ViewerLoading />;
  if (state.err) return <ViewerMessage text={state.err} reload />;
  if (!state.sheets.length) return <ViewerMessage text={t('表格为空')} />;
  const activeSheet = state.sheets.find((s) => s.name === state.active);
  return <>
    <PreviewTable rows={activeSheet?.rows || []} />
    {state.sheets.length > 1 && <DockSlot><DockGroup label={t('工作表')}>
      {state.sheets.map((s) => <DockButton key={s.name} active={state.active === s.name} onClick={() => setState((prev) => ({ ...prev, active: s.name }))}>{s.name}</DockButton>)}
    </DockGroup></DockSlot>}
    <TruncatedNote shown={!!activeSheet?.truncated} />
  </>;
}

function PreviewTable({ rows, header = false }: { rows: string[][]; header?: boolean }) {
  const columns = Math.max(1, ...rows.map((r) => r.length));
  return <div className="jx-preview-grid" tabIndex={0}>
    <table>
      <thead><tr><th />{Array.from({ length: columns }, (_, i) => <th key={i} scope="col">{(i >= 26 ? String.fromCharCode(64 + Math.floor(i / 26)) : '') + String.fromCharCode(65 + i % 26)}</th>)}</tr></thead>
      <tbody>{rows.map((row, ri) => <tr key={ri} className={header && ri === 0 ? 'is-header' : undefined}>
        <th scope="row">{ri + 1}</th>
        {Array.from({ length: columns }, (_, ci) => <td key={ci} className={/^[-−+]?[\d,.]+%?$/.test(row[ci] || '') ? 'is-number' : undefined}>{row[ci]}</td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}

function TruncatedNote({ shown }: { shown: boolean }) {
  return shown ? <DockSlot><DockGroup><span className="jx-dock-note">{t('只显示前 {rows} 行、{columns} 列', { rows: MAX_TABLE_PREVIEW_ROWS, columns: MAX_TABLE_PREVIEW_COLUMNS })}</span></DockGroup></DockSlot> : null;
}
