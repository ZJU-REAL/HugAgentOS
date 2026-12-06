import { useEffect, useMemo, useRef, type Ref } from 'react';
import { t } from '../../../i18n';
import { useRegisterCanvasDocument, type CanvasDocument } from '../canvasDocument';
import { findOffsets, lineAt } from '../find/textSearch';

/** Plain text editor with line numbers. Find selects matches, since a textarea has no DOM ranges to paint. */
export function CodeEditor({ value, readOnly, disabled, wrap = false, tabId, ref, onChange }: {
  value: string;
  readOnly?: boolean;
  disabled?: boolean;
  wrap?: boolean;
  tabId: string | null;
  ref?: Ref<HTMLTextAreaElement>;
  onChange: (value: string) => void;
}) {
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const gutterRef = useRef<HTMLDivElement>(null);
  const listeners = useRef(new Set<() => void>());
  const lineCount = useMemo(() => value.split('\n').length, [value]);
  useEffect(() => { listeners.current.forEach(listener => listener()); }, [value]);

  const doc = useMemo<CanvasDocument>(() => ({ find: {
    search: async query => {
      const text = areaRef.current?.value ?? '';
      return findOffsets(text, query).map(offset => ({
        text: lineAt(text, offset),
        page: text.slice(0, offset).split('\n').length,
        range: () => null,
        reveal: async () => {
          const area = areaRef.current;
          if (!area) return;
          area.setSelectionRange(offset, offset + query.length);
          const lineHeight = parseFloat(getComputedStyle(area).lineHeight);
          area.scrollTop = (text.slice(0, offset).split('\n').length - 1) * lineHeight - area.clientHeight / 2;
        },
      }));
    },
    subscribe: listener => { listeners.current.add(listener); return () => { listeners.current.delete(listener); }; },
  } }), []);
  useRegisterCanvasDocument(tabId, doc);

  return <div className="jx-codeEditor">
    {!wrap && <div ref={gutterRef} className="jx-codeEditor-gutter" aria-hidden>
      {Array.from({ length: lineCount }, (_, index) => index + 1).join('\n')}
    </div>}
    <textarea ref={element => {
      areaRef.current = element;
      if (typeof ref === 'function') ref(element); else if (ref) ref.current = element;
    }} className={wrap ? 'is-wrapped' : ''} aria-label={t('文件内容')} value={value} readOnly={readOnly} disabled={disabled} spellCheck={false}
      onChange={event => onChange(event.target.value)}
      onScroll={event => { if (gutterRef.current) gutterRef.current.scrollTop = event.currentTarget.scrollTop; }} />
  </div>;
}
