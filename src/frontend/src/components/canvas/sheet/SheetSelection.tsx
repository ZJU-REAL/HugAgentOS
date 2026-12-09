import { useEffect, useRef, useState } from 'react';
import { Button, message } from 'antd';
import type { FUniver } from '@univerjs/presets';
import { t } from '../../../i18n';
import { copyToClipboard } from '../../../utils/clipboard';
import { SelectionCard } from '../../common/selection/SelectionCard';

const CARD = { width: 340, height: 78 };

/**
 * Univer draws the grid on a canvas, so there is no DOM selection: the card sits below the
 * selected range instead. One cell is just where the cursor is, so it takes more than one.
 */
export function SheetSelection({ api, text, onQuote }: {
  api: FUniver;
  text: () => string;
  onQuote: (text: string, prompt?: string) => void;
}) {
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  const [hidden, setHidden] = useState(false);
  const hostRef = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    // Wait for the drag that makes the selection to end before covering the sheet.
    const timer = setTimeout(() => {
      const range = api.getActiveWorkbook()?.getActiveSheet().getActiveRange();
      const element = hostRef.current?.parentElement;
      const grid = element?.querySelector('canvas')?.getBoundingClientRect();
      if (!range || !element || !grid || range.getHeight() * range.getWidth() < 2 || !text().trim()) return;
      const host = element.getBoundingClientRect();
      // Cell rectangles are measured from the corner of the drawn grid.
      const last = api.getActiveWorkbook()!.getActiveSheet().getRange(range.getLastRow(), range.getLastColumn()).getCellRect();
      setPosition({
        left: Math.max(8, Math.min(grid.left - host.left + last.right - CARD.width / 2, host.width - CARD.width - 16)),
        top: Math.max(40, Math.min(grid.top - host.top + last.bottom + 8, host.height - CARD.height - 16)),
      });
    }, 350);
    return () => clearTimeout(timer);
  }, [api, text]);
  if (hidden) return null;
  if (!position) return <span ref={hostRef} hidden />;
  const quote = (prompt?: string) => { onQuote(text(), prompt || undefined); setHidden(true); };
  return <div className="jx-sheetSelection" style={position}>
    <SelectionCard placeholder={t('输入修改要求')} onSubmit={quote}>
      <Button type="text" size="small" onClick={() => quote(t('解释这段内容'))}>{t('解释')}</Button>
      <Button type="text" size="small" onClick={() => { void copyToClipboard(text()).then(ok => { if (ok) message.success(t('已复制')); }); }}>{t('复制')}</Button>
    </SelectionCard>
  </div>;
}
