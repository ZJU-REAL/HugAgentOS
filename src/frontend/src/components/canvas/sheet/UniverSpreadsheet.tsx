import { useEffect, useRef, useImperativeHandle, forwardRef, useState, useCallback } from 'react';
import { t } from '../../../i18n';
import { authFetch } from '../../../api';
import { readLimitedArrayBuffer } from '../../../utils/filePreviewSafety';
import { useCanvasPane } from '../useCanvasPane';
import { fileQuote, quoteIntoChat, useCanvasChatId } from '../selection/canvasChat';
import { SheetDock } from './SheetDock';
import { SheetSelection } from './SheetSelection';
import { ViewerLoading, ViewerMessage } from '../../file/viewer';
import './UniverSpreadsheet.css';

type UniverCreationResult = ReturnType<(typeof import('@univerjs/presets'))['createUniver']>;

export interface UniverSpreadsheetHandle { exportXlsx: () => Promise<File>; resetDirty: () => void; }
interface UniverSpreadsheetProps {
  url: string; fileName: string; maxBytes: number; readOnly?: boolean;
  onDirty?: (dirty: boolean) => void; onReadyChange?: (ready: boolean) => void;
}

const EDIT_PATTERNS = [
  'set-range-values', 'set-range-formatted', 'set-style', 'insert-row', 'insert-col',
  'remove-row', 'remove-col', 'delete-range', 'insert-range', 'set-worksheet-name',
  'insert-sheet', 'remove-sheet', 'move-range', 'set-col-width', 'set-row-height',
  'add-worksheet-merge', 'remove-worksheet-merge', 'paste', 'undo', 'redo',
];

export const UniverSpreadsheet = forwardRef<UniverSpreadsheetHandle, UniverSpreadsheetProps>(
  function UniverSpreadsheet({ url, fileName, maxBytes, readOnly = false, onDirty, onReadyChange }, ref) {
    const containerRef = useRef<HTMLDivElement>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);
    const [selectedRange, setSelectedRange] = useState<string | null>(null);
    const [univerAPI, setUniverAPI] = useState<UniverCreationResult['univerAPI'] | null>(null);
    const [ribbonOpen, setRibbonOpen] = useState(false);
    const artifact = useCanvasPane((s) => s.artifact);
    const chatId = useCanvasChatId();

    const univerAPIRef = useRef<UniverCreationResult['univerAPI'] | null>(null);
    const dirtyRef = useRef(false);
    const initDoneRef = useRef(false);
    const fileNameRef = useRef(fileName);
    const resetDirty = useCallback(() => { dirtyRef.current = false; }, []);

    useImperativeHandle(ref, () => ({
      resetDirty,
      async exportXlsx(): Promise<File> {
        const wb = univerAPIRef.current?.getActiveWorkbook();
        if (!wb) throw new Error(univerAPIRef.current ? 'No active workbook' : 'Univer not initialised');
        const XLSX = await import('xlsx');
        const newWb = XLSX.utils.book_new();
        let exported = false;
        try {
          const sheets = wb.getSheets();
          if (sheets?.length) {
            for (const fSheet of sheets) {
              const name = fSheet.getSheetName();
              let values: unknown[][] = [[]];
              try { values = fSheet.getDataRange().getValues() || [[]]; } catch { /* empty sheet */ }
              XLSX.utils.book_append_sheet(newWb, XLSX.utils.aoa_to_sheet(values), name);
            }
            exported = true;
          }
        } catch { /* fall through */ }

        if (!exported) {
          const snapshot = wb.getSnapshot();
          if (!snapshot?.sheetOrder?.length) throw new Error('No workbook data');
          for (const sheetId of snapshot.sheetOrder) {
            const sd = snapshot.sheets?.[sheetId];
            if (!sd) continue;
            const cellData = sd.cellData || {};
            const rowKeys = Object.keys(cellData).map(Number);
            if (!rowKeys.length) { XLSX.utils.book_append_sheet(newWb, XLSX.utils.aoa_to_sheet([[]]), sd.name || sheetId); continue; }
            const maxRow = rowKeys.reduce((a, b) => (b > a ? b : a), 0);
            const aoa: unknown[][] = [];
            for (let r = 0; r <= maxRow; r++) {
              const rowCells = cellData[r] || {};
              const maxCol = Object.keys(rowCells).map(Number).reduce((a, b) => (b > a ? b : a), 0);
              aoa.push(Array.from({ length: maxCol + 1 }, (_, c) => rowCells[c]?.v ?? ''));
            }
            XLSX.utils.book_append_sheet(newWb, XLSX.utils.aoa_to_sheet(aoa as Parameters<typeof XLSX.utils.aoa_to_sheet>[0]), sd.name || sheetId);
          }
        }
        return new File([XLSX.write(newWb, { bookType: 'xlsx', type: 'array' })], fileNameRef.current, {
          type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        });
      },
    }));

    useEffect(() => {
      let disposed = false;
      let univerInstance: UniverCreationResult['univer'] | null = null;
      let parseWorker: Worker | null = null;
      let selectionListener: { dispose: () => void } | null = null;
      const controller = new AbortController();

      (async () => {
        try {
          setLoading(true); setError(null);
          const resp = await authFetch(url, { signal: controller.signal });
          if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
          const buf = await readLimitedArrayBuffer(resp, maxBytes);
          fileNameRef.current = fileName;
          if (disposed) return;

          parseWorker = new Worker(new URL('./xlsxPreview.worker.ts', import.meta.url), { type: 'module' });
          let workbookData: unknown;
          try {
            workbookData = await new Promise<unknown>((resolve, reject) => {
              if (!parseWorker) { reject(new Error(t('电子表格加载失败'))); return; }
              parseWorker.onmessage = (e: MessageEvent<{ ok: boolean; workbookData?: unknown; code?: 'cells' | 'range' | 'parse'; limit?: number; message?: string }>) => {
                const r = e.data;
                if (r.ok) resolve(r.workbookData);
                else if (r.code === 'cells') reject(new Error(t('电子表格内容过多，在线预览最多支持 {n} 个有效单元格，请下载后在本地打开', { n: (r.limit || 0).toLocaleString() })));
                else if (r.code === 'range') reject(new Error(t('电子表格有效范围过大，无法安全在线预览，请下载后在本地打开')));
                else reject(new Error(r.message || t('电子表格加载失败')));
              };
              parseWorker.onerror = () => reject(new Error(t('电子表格加载失败')));
              parseWorker.postMessage({ buffer: buf, fileName: fileNameRef.current }, [buf]);
            });
          } finally { parseWorker?.terminate(); parseWorker = null; }
          if (disposed || !containerRef.current) return;

          const [{ createUniver }, { UniverSheetsCorePreset }, { UniverSheetsFilterPreset }, { UniverSheetsSortPreset }, ...locales] = await Promise.all([
            import('@univerjs/presets'), import('@univerjs/preset-sheets-core'),
            import('@univerjs/presets/preset-sheets-filter'), import('@univerjs/presets/preset-sheets-sort'),
            import('@univerjs/preset-sheets-core/locales/zh-CN'), import('@univerjs/presets/preset-sheets-filter/locales/zh-CN'), import('@univerjs/presets/preset-sheets-sort/locales/zh-CN'),
            import('@univerjs/presets/lib/styles/preset-sheets-filter.css'), import('@univerjs/presets/lib/styles/preset-sheets-sort.css'),
            import('@univerjs/design/lib/index.css'), import('@univerjs/ui/lib/index.css'), import('@univerjs/docs-ui/lib/index.css'),
            import('@univerjs/sheets-ui/lib/index.css'), import('@univerjs/sheets-formula-ui/lib/index.css'), import('@univerjs/sheets-numfmt-ui/lib/index.css'),
          ]);
          if (disposed || !containerRef.current) return;

          type CreateUniverOptions = Parameters<typeof createUniver>[0];
          const { univer, univerAPI: created } = createUniver({
            darkMode: document.documentElement.dataset.theme === 'dark',
            locale: 'zhCN' as CreateUniverOptions['locale'],
            locales: { zhCN: Object.assign({}, ...locales.slice(0, 3).map((l) => (l as { default: object }).default)) } as CreateUniverOptions['locales'],
            presets: [
              UniverSheetsCorePreset({ container: containerRef.current, ribbonType: 'simple', footer: false }),
              UniverSheetsFilterPreset(), UniverSheetsSortPreset(),
            ],
          });
          if (disposed) { univer.dispose(); return; }
          univerInstance = univer; univerAPIRef.current = created;

          const workbook = created.createWorkbook(workbookData as Parameters<typeof created.createWorkbook>[0]);
          if (readOnly) workbook.setEditable(false);
          onReadyChange?.(true);
          setUniverAPI(created);
          selectionListener = workbook.onSelectionChange(() => {
            setSelectedRange(workbook.getActiveSheet().getActiveRange()?.getA1Notation(true) ?? null);
          });

          setTimeout(() => {
            if (disposed) return;
            initDoneRef.current = true;
            created.onCommandExecuted?.((cmd) => {
              if (!initDoneRef.current || dirtyRef.current) return;
              const id = (cmd?.id || '').toLowerCase();
              if (EDIT_PATTERNS.some((p) => id.includes(p))) { dirtyRef.current = true; onDirty?.(true); }
            });
          }, 2000);
        } catch (err: unknown) {
          if (!disposed) { console.error('[UniverSpreadsheet]', err); setError(err instanceof Error ? err.message : t('电子表格加载失败')); }
        } finally { if (!disposed) setLoading(false); }
      })();

      return () => {
        disposed = true; controller.abort(); parseWorker?.terminate(); selectionListener?.dispose();
        setSelectedRange(null); setUniverAPI(null);
        const instance = univerInstance;
        setTimeout(() => { try { instance?.dispose(); } catch { /* already gone */ } });
        onReadyChange?.(false); univerAPIRef.current = null; dirtyRef.current = false; initDoneRef.current = false;
      };
    }, [fileName, maxBytes, url, readOnly]); // eslint-disable-line react-hooks/exhaustive-deps

    const selectionText = () => {
      const rows = univerAPI?.getActiveWorkbook()?.getActiveSheet().getActiveRange()?.getDisplayValues() ?? [];
      while (rows.length && rows[rows.length - 1].every((c) => !c)) rows.pop();
      return rows.map((row) => row.join('\t')).join('\n');
    };

    if (error) return <ViewerMessage text={error} reload />;
    return (
      <div className={`jx-canvas-univer${ribbonOpen ? ' is-ribbonOpen' : ''}`}>
        <div ref={containerRef} className="jx-canvas-univer-host" />
        {loading && <div className="jx-canvas-univer-loading"><ViewerLoading /></div>}
        {univerAPI && <>
          <SheetDock api={univerAPI} readOnly={readOnly} ribbonOpen={ribbonOpen} onToggleRibbon={() => setRibbonOpen((open) => !open)} />
          {selectedRange && chatId && artifact && <SheetSelection key={selectedRange} api={univerAPI} text={selectionText}
            onQuote={(text, prompt) => quoteIntoChat(chatId, fileQuote(artifact, text, selectedRange), prompt)} />}
        </>}
      </div>
    );
  },
);
