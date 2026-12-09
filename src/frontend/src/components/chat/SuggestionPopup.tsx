import { Fragment, useEffect, useRef, type ReactNode } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { Check } from 'lucide-react';
import { usePopupFlip } from '../../hooks/usePopupFlip';

export interface SuggestionRow {
  key: string;
  label: string;
  group?: string;
  icon?: ReactNode;
  extra?: string;
  checked?: boolean;
  title?: string;
}

interface SuggestionPopupProps {
  label: string;
  rows: SuggestionRow[];
  visible: boolean;
  selectedIndex: number;
  onSelect: (index: number) => void;
  onHover: (index: number) => void;
  /** 没有匹配时的一行，例如「没有找到 …」 */
  empty?: ReactNode;
}

const MAX_HEIGHT = 420;

/** 输入框里敲 @ 或 / 时的候选列表。焦点留在编辑器里，键盘由编辑器转发。 */
export function SuggestionPopup({ label, rows, visible, selectedIndex, onSelect, onHover, empty }: SuggestionPopupProps) {
  const itemRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const popupRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (visible) itemRefs.current[selectedIndex]?.scrollIntoView({ block: 'nearest' });
  }, [selectedIndex, visible]);
  const show = visible && (rows.length > 0 || !!empty);
  // 上方空间不够（例如项目页里输入框贴近顶部）时翻到光标所在行下面
  const { below, belowTop } = usePopupFlip(popupRef, show, MAX_HEIGHT);
  return <AnimatePresence>
    {show && <motion.div ref={popupRef} className={`jx-menu jx-suggest${below ? ' jx-suggest--below' : ''}`}
      style={below && belowTop != null ? { top: belowTop } : undefined}
      role="listbox" aria-label={label} onMouseDown={(event) => event.preventDefault()}
      initial={{ opacity: 0, y: below ? -6 : 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: below ? -4 : 4 }}
      transition={{ duration: 0.16, ease: 'easeOut' }}>
      {rows.length === 0 && <div className="jx-menuEmpty">{empty}</div>}
      {rows.map((row, index) => <Fragment key={row.key}>
        {row.group !== rows[index - 1]?.group && (row.group
          ? <div className="jx-menuGroup" role="presentation">{row.group}</div>
          : index > 0 && <div className="jx-menuDivider" role="separator" />)}
        <button ref={(element) => { itemRefs.current[index] = element; }} type="button" role="option"
          aria-selected={index === selectedIndex} title={row.title}
          className={`jx-menuItem${index === selectedIndex ? ' is-open' : ''}`}
          onMouseEnter={() => onHover(index)} onClick={() => onSelect(index)}>
          {row.icon}<span className="jx-menuItem-label">{row.label}</span>
          {row.extra && <span className="jx-menuItem-extra">{row.extra}</span>}
          {row.checked && <Check />}
        </button>
      </Fragment>)}
    </motion.div>}
  </AnimatePresence>;
}
