import { useEffect, useReducer, useState, type ReactNode } from 'react';
import { Dropdown, Input, Popover } from 'antd';
import type { FUniver } from '@univerjs/presets';
import { ChevronDown, Plus, Redo2, Undo2 } from 'lucide-react';
import { t } from '../../../i18n';
import { DockButton, DockGroup, DockSlot, useViewerHost } from '../../file/viewer';
import { IconButton } from '../../ui';

/** More sheets than this collapse into one menu. */
const SHEETS_IN_ROW = 4;
const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2];

interface SheetDockProps {
  api: FUniver;
  readOnly: boolean;
  ribbonOpen: boolean;
  onToggleRibbon: () => void;
}

/** Sheets, undo and the few things people do to a selection; the full ribbon opens with 格式. */
export function SheetDock({ api, readOnly, ribbonOpen, onToggleRibbon }: SheetDockProps) {
  const { compact } = useViewerHost();
  const [, refresh] = useReducer((count: number) => count + 1, 0);
  useEffect(() => {
    const { Event } = api;
    const listeners = [Event.ActiveSheetChanged, Event.SheetCreated, Event.SheetDeleted, Event.SheetNameChanged, Event.SheetZoomChanged]
      .map(event => api.addEvent(event, () => queueMicrotask(refresh)));
    return () => listeners.forEach(listener => listener.dispose());
  }, [api]);

  const workbook = api.getActiveWorkbook();
  if (!workbook) return null;
  const sheets = workbook.getSheets();
  const active = workbook.getActiveSheet();
  const activeId = active.getSheetId();
  const addSheet = () => { workbook.insertSheet(); };
  const manage = [
    { key: 'copy', label: t('创建副本'), onClick: () => { workbook.duplicateSheet(active); } },
    ...(sheets.length > 1 ? [{ key: 'delete', label: t('删除'), onClick: () => { workbook.deleteSheet(active); } }] : []),
  ];

  return <DockSlot>
    <DockGroup label={t('工作表')}>
      {sheets.length > SHEETS_IN_ROW || compact
        ? <Dropdown trigger={['click']} placement="topLeft" menu={{ selectedKeys: [activeId], items: [
          ...sheets.map(sheet => ({ key: sheet.getSheetId(), label: sheet.getSheetName(), onClick: () => { workbook.setActiveSheet(sheet); } })),
          ...(readOnly ? [] : [{ key: 'line', type: 'divider' as const }, { key: 'add', icon: <Plus />, label: t('新建工作表'), onClick: addSheet }]),
        ] }}><DockButton active>{active.getSheetName()}<ChevronDown /></DockButton></Dropdown>
        : <>
          {sheets.map(sheet => {
            const on = sheet.getSheetId() === activeId;
            const tab = <DockButton key={sheet.getSheetId()} active={on} onClick={on ? undefined : () => { workbook.setActiveSheet(sheet); }}>{sheet.getSheetName()}</DockButton>;
            return on && !readOnly ? <SheetName key={sheet.getSheetId()} name={sheet.getSheetName()} onRename={name => { sheet.setName(name); refresh(); }} items={manage}>{tab}</SheetName> : tab;
          })}
          {!readOnly && <IconButton label={t('新建工作表')} icon={<Plus />} onClick={addSheet} />}
        </>}
    </DockGroup>
    {!readOnly && <DockGroup>
      <IconButton label={t('撤销')} icon={<Undo2 />} onClick={() => { void api.undo(); }} />
      <IconButton label={t('重做')} icon={<Redo2 />} onClick={() => { void api.redo(); }} />
      <DockButton active={ribbonOpen} onClick={onToggleRibbon}>{t('格式')}</DockButton>
      <Dropdown trigger={['click']} placement="top" menu={{ items: [
        { key: 'desc', label: t('从大到小'), onClick: () => sortSelection(api, false) },
        { key: 'asc', label: t('从小到大'), onClick: () => sortSelection(api, true) },
      ] }}><DockButton>{t('排序')}</DockButton></Dropdown>
      <DockButton active={!!active.getFilter()} onClick={() => { toggleFilter(api); refresh(); }}>{t('筛选')}</DockButton>
    </DockGroup>}
    <DockGroup>
      <Totals api={api} />
      {!compact && <Dropdown trigger={['click']} placement="top" menu={{ items: ZOOMS.map(zoom => ({
        key: String(zoom), label: `${zoom * 100}%`, onClick: () => { active.zoom(zoom); refresh(); },
      })) }}><DockButton aria-label={t('缩放')}>{Math.round(active.getZoom() * 100)}%</DockButton></Dropdown>}
    </DockGroup>
  </DockSlot>;
}

/** Click the sheet already on screen to rename, copy or delete it. */
function SheetName({ name, onRename, items, children }: {
  name: string; onRename: (name: string) => void; items: Array<{ key: string; label: string; onClick: () => void }>; children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const rename = (value: string) => { if (value.trim() && value.trim() !== name) onRename(value.trim()); setOpen(false); };
  return <Popover trigger="click" open={open} onOpenChange={setOpen} destroyOnHidden content={<div className="jx-sheetMenu">
    <Input autoFocus defaultValue={name} aria-label={t('工作表名称')} onPressEnter={event => rename(event.currentTarget.value)} />
    {items.map(item => <button key={item.key} type="button" className="jx-sheetMenu-item" onClick={() => { item.onClick(); setOpen(false); }}>{item.label}</button>)}
  </div>}>{children}</Popover>;
}

function selectionValues(api: FUniver): number[] {
  const range = api.getActiveWorkbook()?.getActiveSheet().getActiveRange();
  return (range?.getValues() ?? []).flat().filter(value => value !== null && value !== undefined && value !== '').map(Number).filter(Number.isFinite);
}

function Totals({ api }: { api: FUniver }) {
  const [values, setValues] = useState<number[]>([]);
  const sum = values.reduce((total, value) => total + value, 0);
  const text = (value: number) => value.toLocaleString(undefined, { maximumFractionDigits: 4 });
  const rows: Array<[string, string]> = values.length ? [
    [t('求和'), text(sum)], [t('平均'), text(sum / values.length)], [t('计数'), text(values.length)],
    [t('最大'), text(values.reduce((best, value) => Math.max(best, value)))], [t('最小'), text(values.reduce((best, value) => Math.min(best, value)))],
  ] : [];
  return <Dropdown trigger={['click']} placement="top" onOpenChange={open => { if (open) setValues(selectionValues(api)); }}
    menu={{ items: rows.length ? rows.map(([label, value]) => ({ key: label, label, extra: value })) : [{ key: 'none', disabled: true, label: t('请选择包含数字的单元格') }] }}>
    <DockButton>{t('求和')}</DockButton>
  </Dropdown>;
}

/** One cell means “this column of the whole table”; its first row stays as the header. */
function tableRange(api: FUniver) {
  const sheet = api.getActiveWorkbook()?.getActiveSheet();
  const selected = sheet?.getActiveRange();
  if (!sheet || !selected) return null;
  if (selected.getHeight() > 1) return { range: selected, column: 0 };
  const data = sheet.getDataRange();
  if (data.getHeight() < 3) return null;
  return { range: sheet.getRange(data.getRow() + 1, data.getColumn(), data.getHeight() - 1, data.getWidth()), column: selected.getColumn() - data.getColumn() };
}

function sortSelection(api: FUniver, ascending: boolean) {
  const target = tableRange(api);
  if (target && target.column >= 0 && target.column < target.range.getWidth()) target.range.sort({ column: target.column, ascending });
}

function toggleFilter(api: FUniver) {
  const sheet = api.getActiveWorkbook()?.getActiveSheet();
  const filter = sheet?.getFilter();
  if (filter) filter.remove(); else sheet?.getDataRange().createFilter();
}
