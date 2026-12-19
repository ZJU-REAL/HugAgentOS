import { useCallback, useMemo, useRef, useState } from 'react';

const MIN_WIDTH = 48;
const LS_PREFIX = 'jx.colw.';

function loadWidths(storageKey?: string): Record<string, number> {
  if (!storageKey) return {};
  try { const raw = localStorage.getItem(LS_PREFIX + storageKey); return raw ? JSON.parse(raw) : {}; } catch { return {}; }
}

function saveWidths(storageKey: string | undefined, widths: Record<string, number>): void {
  if (!storageKey) return;
  try { localStorage.setItem(LS_PREFIX + storageKey, JSON.stringify(widths)); } catch { /* ignore */ }
}

interface HeaderCellProps {
  width?: number; resizable?: boolean; onResize?: (next: number) => void;
  children?: React.ReactNode; style?: React.CSSProperties; [key: string]: unknown;
}

function ResizableHeaderCell({ width, resizable, onResize, children, style, ...rest }: HeaderCellProps) {
  const thRef = useRef<HTMLTableCellElement>(null);
  const onPointerDown = useCallback((e: React.PointerEvent) => {
    if (!onResize) return;
    e.preventDefault(); e.stopPropagation();
    const startX = e.clientX, startW = thRef.current?.offsetWidth ?? width ?? MIN_WIDTH;
    const move = (ev: PointerEvent) => onResize(Math.max(MIN_WIDTH, Math.round(startW + (ev.clientX - startX))));
    const up = () => {
      window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up);
      document.body.style.userSelect = ''; document.body.style.cursor = '';
    };
    document.body.style.userSelect = 'none'; document.body.style.cursor = 'col-resize';
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
  }, [onResize, width]);

  if (!resizable) return <th {...rest} style={style}>{children}</th>;
  return (
    <th {...rest} ref={thRef} style={{ ...style, position: 'relative' }}>
      {children}
      <span className="jx-col-resize-handle" onPointerDown={onPointerDown} onClick={(e) => e.stopPropagation()} />
    </th>
  );
}

const RESIZABLE_COMPONENTS = { header: { cell: ResizableHeaderCell } };
type AnyColumn = Record<string, unknown> & { key?: React.Key; dataIndex?: React.Key | React.Key[]; width?: number | string; fixed?: unknown };

export function useResizableColumns<C extends AnyColumn>(
  baseColumns: C[],
  opts?: { storageKey?: string },
): { columns: C[]; components: typeof RESIZABLE_COMPONENTS; tableProps: { tableLayout: 'fixed' } } {
  const storageKey = opts?.storageKey;
  const [widths, setWidths] = useState<Record<string, number>>(() => loadWidths(storageKey));
  const handleResize = useCallback((colKey: string) => (next: number) => {
    setWidths((prev) => { const merged = { ...prev, [colKey]: next }; saveWidths(storageKey, merged); return merged; });
  }, [storageKey]);

  const columns = useMemo(() => baseColumns.map((col, idx) => {
    const colKey = String(col.key ?? (Array.isArray(col.dataIndex) ? col.dataIndex.join('.') : col.dataIndex) ?? idx);
    const effectiveWidth = widths[colKey] ?? col.width;
    const resizable = typeof effectiveWidth === 'number' && !col.fixed;
    return {
      ...col, width: effectiveWidth,
      onHeaderCell: () => ({ width: typeof effectiveWidth === 'number' ? effectiveWidth : undefined, resizable, onResize: resizable ? handleResize(colKey) : undefined }),
    } as C;
  }), [baseColumns, widths, handleResize]);

  return { columns, components: RESIZABLE_COMPONENTS, tableProps: { tableLayout: 'fixed' } };
}
