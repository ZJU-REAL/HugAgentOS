import type { ReactNode } from 'react';
import { useEffect, useRef, useState } from 'react';
import { Input } from 'antd';
import { ArrowLeft, Search, X } from 'lucide-react';
import { t } from '../../i18n';
import { IconButton } from './controls';

interface PageProps {
  title?: ReactNode;
  /** 标题后面紧跟的分段切换，例如「运行 / 异常 / 质量」 */
  tabs?: ReactNode;
  /** 标题行右侧：图标按钮在前，唯一的主按钮放最后 */
  actions?: ReactNode;
  /** page 832 居中（默认）、set 640（设置与表单）、full 铺满（后台多列表格） */
  width?: 'page' | 'set' | 'full';
  /** 占满宿主高度，底部不留白（内容自己滚动） */
  fill?: boolean;
  /** 嵌在别的页面里：不要内边距 */
  bare?: boolean;
  onBack?: () => void;
  className?: string;
  children: ReactNode;
}

/** 模块页的统一版心：一行标题加操作，下面直接是内容。没有副标题，也没有第二排工具栏。 */
export function Page({ title, tabs, actions, width = 'page', fill, bare, onBack, className = '', children }: PageProps) {
  return <div className={`jx-page jx-page--${width}${fill ? ' is-fill' : ''}${bare ? ' is-bare' : ''} ${className}`}>
    {(title || tabs || actions || onBack) && <header className="jx-pageHead">
      {onBack && <IconButton label={t('返回')} icon={<ArrowLeft />} onClick={onBack} />}
      {title && <h1>{title}</h1>}
      {tabs}
      {/* layout-ok: the header row wraps as a whole */}
      {actions && <div className="jx-pageActions">{actions}</div>}
    </header>}
    {children}
  </div>;
}

interface SearchActionProps {
  value: string; onChange: (value: string) => void; placeholder?: string;
  /** 停止输入多少毫秒后才回调 onChange（查询走接口时用）；清空、Esc、回车立即回调。不传则每次输入都回调 */
  debounce?: number;
}

/** 标题行里的搜索：平时是一个图标，点开才占位置；有内容时保持展开。 */
export function SearchAction({ value, onChange, placeholder = t('搜索'), debounce }: SearchActionProps) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(value);
  const [synced, setSynced] = useState(value);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  // 外面改了值（例如「清除筛选」），输入框跟着变
  if (value !== synced) { setSynced(value); setDraft(value); }
  useEffect(() => () => clearTimeout(timer.current), []);
  const text = debounce ? draft : value;
  const emit = (next: string, now = false) => {
    if (!debounce) { onChange(next); return; }
    setDraft(next);
    clearTimeout(timer.current);
    if (now || !next) { setSynced(next); onChange(next); return; }
    timer.current = setTimeout(() => { setSynced(next); onChange(next); }, debounce);
  };
  if (!open && !text) return <IconButton label={placeholder} icon={<Search />} onClick={() => setOpen(true)} />;
  return <Input className="jx-pageSearch" autoFocus value={text} placeholder={placeholder} aria-label={placeholder}
    prefix={<Search />} onChange={event => emit(event.target.value)}
    onPressEnter={() => { if (debounce && draft !== value) emit(draft, true); }}
    onBlur={() => { if (!text) setOpen(false); }}
    onKeyDown={event => { if (event.key === 'Escape') { emit('', true); setOpen(false); } }}
    suffix={text ? <X role="button" aria-label={t('清空')} onMouseDown={event => event.preventDefault()} onClick={() => { emit('', true); setOpen(false); }} /> : undefined} />;
}
