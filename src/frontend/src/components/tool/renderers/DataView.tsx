import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { CheckOutlined, CopyOutlined } from '@ant-design/icons';
import { findCitedRange } from '../../../utils/highlight';
import { WindowedText } from '../../common/WindowedText';
import { t } from '../../../i18n';

interface DataViewProps {
  value: unknown;
  focus?: string;
  maxHeight?: number;
  className?: string;
}

type Path = Array<string | number>;
interface ViewCtx { focusPath: Path | null; fragment?: string; onHitRef?: (el: HTMLElement | null) => void; }

const PAGE = 12;
const LONG_TEXT = 120;
const OPEN_DEPTH = 2;
const TITLE_KEYS = ['title', '标题', '文件名称', '企业名称', '产品名称', 'name', '名称', 'document_name', 'file_name'];
const URL_RE = /^https?:\/\/\S+$/i;

const isPlainObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const onFocusPath = (focus: Path | null, path: Path) => !!focus && path.length <= focus.length && path.every((s, i) => focus[i] === s);
const getAt = (root: unknown, path: Path) => path.reduce<unknown>((acc, k) => (acc == null ? undefined : (acc as Record<string | number, unknown>)[k]), root);

function firstTitle(obj: Record<string, unknown>): { key: string; text: string } | null {
  for (const key of TITLE_KEYS) {
    const v = obj[key];
    if ((typeof v === 'string' || typeof v === 'number') && String(v).trim()) return { key, text: String(v) };
  }
  return null;
}

function findFocusPath(root: unknown, fragment: string): Path | null {
  if (!fragment) return null;
  let found: Path | null = null;
  const walk = (node: unknown, path: Path): boolean => {
    if (found) return true;
    if (typeof node === 'string') { if (findCitedRange(node, fragment)) { found = path; return true; } return false; }
    if (Array.isArray(node)) return node.some((v, i) => walk(v, [...path, i]));
    if (isPlainObject(node)) return Object.entries(node).some(([k, v]) => walk(v, [...path, k]));
    return false;
  };
  walk(root, []);
  return found;
}

function ValueCell({ value, fragment, onHitRef }: { value: unknown; fragment?: string; onHitRef?: (el: HTMLElement | null) => void }) {
  if (value === null || value === undefined || value === '') return <span className="jx-dv-empty">—</span>;
  if (typeof value === 'boolean') return <span className="jx-dv-bool">{value ? t('是') : t('否')}</span>;
  if (typeof value === 'number') return <span className="jx-dv-num">{value.toLocaleString('zh-CN')}</span>;
  const text = String(value);
  if (URL_RE.test(text)) return <a className="jx-dv-link" href={text} target="_blank" rel="noopener noreferrer">{text}</a>;
  return <WindowedText className="jx-dv-text" text={text} fragment={fragment} onHitRef={onHitRef} />;
}

function Fields({ data, depth, path, ctx, skipKeys }: { data: Record<string, unknown>; depth: number; path: Path; ctx: ViewCtx; skipKeys?: string[] }) {
  const skip = new Set(skipKeys || []);
  const entries = Object.entries(data).filter(([k, v]) => !skip.has(k) && v !== undefined);
  if (!entries.length) return <div className="jx-dv-empty">{t('暂无内容')}</div>;
  return (
    <div className="jx-dv-fields">
      {entries.map(([key, value]) => <Field key={key} label={key} value={value} depth={depth} path={[...path, key]} ctx={ctx} />)}
    </div>
  );
}

function Field({ label, value, depth, path, ctx }: { label: string; value: unknown; depth: number; path: Path; ctx: ViewCtx }) {
  const inFocus = onFocusPath(ctx.focusPath, path);
  const [open, setOpen] = useState(depth < OPEN_DEPTH || inFocus);
  const [shown, setShown] = useState(PAGE);

  if (!value || typeof value !== 'object') {
    if (typeof value === 'string' && value.length > LONG_TEXT) {
      return (
        <div className="jx-dv-block">
          <div className="jx-dv-label jx-dv-label--block">{label}</div>
          <div className="jx-dv-longText">
            <ValueCell value={value} fragment={inFocus ? ctx.fragment : undefined} onHitRef={inFocus ? ctx.onHitRef : undefined} />
          </div>
        </div>
      );
    }
    return <div className="jx-dv-row"><div className="jx-dv-label">{label}</div><div className="jx-dv-value"><ValueCell value={value} /></div></div>;
  }

  if (Array.isArray(value)) {
    if (!value.length) {
      return <div className="jx-dv-row"><div className="jx-dv-label">{label}</div><div className="jx-dv-value"><span className="jx-dv-empty">—</span></div></div>;
    }
    if (value.every((v) => !v || typeof v !== 'object')) {
      return (
        <div className="jx-dv-row">
          <div className="jx-dv-label">{label}</div>
          <div className="jx-dv-value jx-dv-chips">{value.map((v, i) => <span key={i} className="jx-dv-chip">{String(v)}</span>)}</div>
        </div>
      );
    }
  }

  const isArr = Array.isArray(value);
  const obj = isArr ? null : (value as Record<string, unknown>);
  return (
    <div className="jx-dv-group">
      <button type="button" className="jx-dv-groupHead" onClick={() => setOpen(!open)}>
        <span className={`jx-dv-caret${open ? ' jx-dv-caret--open' : ''}`} aria-hidden />
        <span className="jx-dv-groupLabel">{label}</span>
        <span className="jx-dv-groupMeta">{isArr ? t('共 {n} 条', { n: value.length }) : t('共 {n} 项', { n: Object.keys(obj!).length })}</span>
      </button>
      {open && (isArr ? (
        <div className="jx-dv-cards">
          {value.slice(0, shown).map((item, i) => <RecordCard key={i} index={i} value={item} depth={depth + 1} path={[...path, i]} ctx={ctx} />)}
          {value.length > shown && (
            <button type="button" className="jx-dv-more" onClick={() => setShown(shown + PAGE)}>
              {t('显示更多（还有 {n} 条）', { n: value.length - shown })}
            </button>
          )}
        </div>
      ) : (
        <div className="jx-dv-nested"><Fields data={obj!} depth={depth + 1} path={path} ctx={ctx} /></div>
      ))}
    </div>
  );
}

function RecordCard({ index, value, depth, path, ctx, bare }: { index?: number; value: unknown; depth: number; path: Path; ctx: ViewCtx; bare?: boolean }) {
  if (!isPlainObject(value)) {
    return <div className={bare ? 'jx-dv-fields' : 'jx-dv-card'}><ValueCell value={value} fragment={ctx.fragment} onHitRef={ctx.onHitRef} /></div>;
  }
  const title = firstTitle(value);
  const citeId = typeof value.cite_id === 'string' ? value.cite_id : '';
  const focused = onFocusPath(ctx.focusPath, path);
  const hasHead = !!title || index !== undefined;
  return (
    <div className={`${bare ? 'jx-dv-bareCard' : 'jx-dv-card'}${focused ? ' jx-dv-card--focus' : ''}`}>
      {hasHead && (
        <div className="jx-dv-cardHead">
          {index !== undefined && <span className="jx-dv-cardIdx">{index + 1}</span>}
          {title && <span className="jx-dv-cardTitle">{title.text}</span>}
          {citeId && <span className="jx-tr-citeTag">{citeId}</span>}
        </div>
      )}
      <Fields data={value} depth={depth} path={path} ctx={ctx} skipKeys={hasHead ? [title?.key || '', citeId ? 'cite_id' : ''].filter(Boolean) : []} />
    </div>
  );
}

export function DataView({ value, focus, maxHeight = 420, className }: DataViewProps) {
  const parsed = useMemo(() => {
    if (typeof value !== 'string') return value;
    const trimmed = value.trim();
    if (!trimmed || !/^[[{]/.test(trimmed)) return value;
    try { return JSON.parse(trimmed); } catch { return value; }
  }, [value]);

  const rawText = useMemo(() => {
    if (typeof parsed === 'string') return parsed;
    try { return JSON.stringify(parsed, null, 2); } catch { return String(parsed); }
  }, [parsed]);

  const focusPath = useMemo(() => (focus ? findFocusPath(parsed, focus) : null), [parsed, focus]);
  const recordPath = useMemo<Path | null>(() => {
    if (!focusPath?.length) return null;
    for (let i = focusPath.length - 1; i >= 0; i--) {
      const candidate = focusPath.slice(0, i);
      if (isPlainObject(getAt(parsed, candidate))) return candidate;
    }
    return null;
  }, [focusPath, parsed]);

  const [focusOnly, setFocusOnly] = useState(true);
  const [raw, setRaw] = useState(false);
  const [uncapped, setUncapped] = useState(false);
  const [overflowing, setOverflowing] = useState(false);
  const [copied, setCopied] = useState(false);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const hitRef = useRef<HTMLElement | null>(null);

  const narrowed = !!recordPath?.length && focusOnly && !raw;
  const shown = narrowed ? getAt(parsed, recordPath!) : parsed;
  const trail = narrowed ? recordPath!.map((s) => (typeof s === 'number' ? `#${s + 1}` : s)).join(' › ') : '';

  useEffect(() => {
    const wrap = bodyRef.current, hit = hitRef.current;
    if (!wrap || !hit) return;
    const offset = hit.getBoundingClientRect().top - wrap.getBoundingClientRect().top;
    if (offset >= 0 && offset < wrap.clientHeight - 40) return;
    wrap.scrollTop = Math.max(0, wrap.scrollTop + offset - wrap.clientHeight / 3);
  }, [focusPath, raw, narrowed, parsed]);

  useLayoutEffect(() => {
    const wrap = bodyRef.current;
    if (wrap) setOverflowing(wrap.scrollHeight > wrap.clientHeight + 4);
  }, [parsed, raw, uncapped, narrowed]);

  const doCopy = () => {
    const done = () => { setCopied(true); setTimeout(() => setCopied(false), 1800); };
    const write = navigator.clipboard?.writeText(rawText);
    if (write) write.then(done).catch(() => {}); else done();
  };

  const summary = typeof parsed === 'string' ? t('{n} 字', { n: parsed.length.toLocaleString('zh-CN') })
    : Array.isArray(parsed) ? t('共 {n} 条', { n: parsed.length })
    : isPlainObject(parsed) ? t('共 {n} 项', { n: Object.keys(parsed).length }) : '';
  const ctx: ViewCtx = { focusPath, fragment: focus, onHitRef: (el) => { hitRef.current = el; } };

  const body = raw ? <pre className="jx-dv-raw">{rawText}</pre>
    : typeof shown === 'string' ? <div className="jx-dv-plain"><WindowedText text={shown} fragment={focus} onHitRef={ctx.onHitRef} /></div>
    : Array.isArray(shown) ? <Field label={t('结果列表')} value={shown} depth={0} path={[]} ctx={ctx} />
    : isPlainObject(shown) ? <RecordCard bare value={shown} depth={narrowed ? 1 : 0} path={narrowed ? recordPath! : []} ctx={ctx} />
    : <div className="jx-dv-plain">{String(shown ?? '')}</div>;

  return (
    <div className={`jx-dv${className ? ` ${className}` : ''}`}>
      <div className="jx-dv-bar">
        <span className="jx-dv-barMeta">{narrowed ? t('引用出处：{trail}', { trail }) : summary}</span>
        <span className="jx-dv-barActions">
          {!!recordPath?.length && !raw && (
            <button type="button" className="jx-dv-barBtn" onClick={() => setFocusOnly(!focusOnly)}>
              {focusOnly ? t('查看完整结果') : t('只看引用出处')}
            </button>
          )}
          {typeof parsed !== 'string' && (
            <button type="button" className="jx-dv-barBtn" onClick={() => setRaw(!raw)}>
              {raw ? t('结构视图') : t('原始 JSON 文本')}
            </button>
          )}
          <button type="button" className="jx-dv-barBtn" onClick={doCopy}>
            {copied ? <CheckOutlined /> : <CopyOutlined />}
            {copied ? t('已复制') : t('复制')}
          </button>
        </span>
      </div>
      <div className={`jx-dv-body${overflowing && !uncapped ? ' jx-dv-body--capped' : ''}${raw ? ' jx-dv-body--raw' : ''}`} style={uncapped ? undefined : { maxHeight }} ref={bodyRef}>
        {body}
      </div>
      {(overflowing || uncapped) && (
        <button type="button" className="jx-dv-expand" onClick={() => setUncapped(!uncapped)}>
          {uncapped ? t('收起内容') : t('展开全部内容')}
        </button>
      )}
    </div>
  );
}

export default DataView;
