import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Button, Select } from 'antd';
import { useResetOnChange } from '../../../hooks/useResetOnChange';
import { t } from '../../../i18n';
import type { LibraryRow, LibraryGroup } from './selection';

export interface MarketEntry extends Omit<LibraryRow, 'action'> {
  category: string;
  /** 参与搜索的文字：简介、标签、作者 */
  keywords: string;
  installed?: boolean;
  /** 传了才在行上显示「安装」；需要填凭据时由详情接着问 */
  install?: () => void;
  installing?: boolean;
}

/** 一类能力的市场：清单数据加详情怎么画。页面里的「市场」标签和别处的安装弹窗都用它。 */
export interface MarketSource {
  entries: MarketEntry[];
  loading: boolean;
  error: string | null;
  reload: () => Promise<void>;
  detail: (id: string) => ReactNode;
  /** 后台的批量管理：有值时清单前面出勾选框，右侧换成选中的清单 */
  batch?: MarketBatch;
  dialogs?: ReactNode;
}

export interface MarketBatch { checks: { ids: string[]; onToggle: (id: string, checked: boolean) => void }; head: ReactNode; detail: ReactNode }

/** 拉一份市场清单；第一次 active 时才请求，请求失败保留原因。 */
export function useMarketItems<T>(active: boolean, load: () => Promise<T[]>, failure: string) {
  const [items, setItems] = useState<T[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const read = useCallback(() => load()
    .then(next => { setItems(next); setLoaded(true); setError(null); })
    .catch((reason: Error) => setError(reason.message || failure)), [load, failure]);
  const reload = useCallback(() => { setError(null); return read(); }, [read]);
  useResetOnChange([active], () => setError(null));
  // 换了数据来源才重新拉；来回切标签页、清空搜索不重复下载整份清单（重试走 reload）
  useResetOnChange([read], () => setLoaded(false));
  useEffect(() => { if (active && !loaded) void read(); }, [active, loaded, read]);
  return { items, setItems, error, reload, loading: active && !loaded && !error };
}

/** 详情按需加载，切到别的条目时丢弃上一次的结果。 */
export function useMarketDetail<T>(id: string, load: (id: string) => Promise<T>) {
  const [result, setResult] = useState<{ id: string; data?: T; error?: string }>({ id: '' });
  const latest = useRef('');
  const reload = useCallback(() => {
    latest.current = id;
    return load(id).then(data => { if (latest.current === id) setResult({ id, data }); })
      .catch((reason: Error) => { if (latest.current === id) setResult({ id, error: reason.message || t('加载详情失败') }); });
  }, [id, load]);
  useEffect(() => { void reload(); return () => { latest.current = ''; }; }, [reload]);
  const current = result.id === id ? result : undefined;
  return { data: current?.data, error: current?.error, reload };
}

const toRow = ({ install, installing, installed, ...entry }: MarketEntry): LibraryRow => ({
  ...entry,
  note: entry.note ?? (installing ? t('安装中') : installed ? t('已安装') : undefined),
  action: install && !installed && !installing ? <Button size="small" onClick={install}>{t('安装')}</Button> : undefined,
});

/** 按分类分组，支持搜索和只看一类。 */
export function useMarketGroups(source: MarketSource, query: string): { groups: LibraryGroup[]; filter: ReactNode } {
  const [category, setCategory] = useState('');
  const categories = useMemo(() => [...new Set(source.entries.map(entry => entry.category))], [source.entries]);
  const needle = query.trim().toLowerCase();
  const active = categories.includes(category) ? category : '';
  // 搜索用的小写文字只算一次；分组随清单、关键词、分类变化才重算
  const haystacks = useMemo(() => new Map(source.entries.map(entry => [entry, `${entry.name} ${entry.keywords}`.toLowerCase()])), [source.entries]);
  const groups = useMemo(() => categories.filter(name => !active || name === active).map(name => ({
    key: name,
    title: t(name) || t('其他'),
    rows: source.entries.filter(entry => entry.category === name && (!needle || haystacks.get(entry)!.includes(needle))).map(toRow),
  })).filter(group => group.rows.length), [categories, active, source.entries, needle, haystacks]);
  const filter = <>
    {categories.length > 1 && <Select size="small" aria-label={t('分类')} value={active} onChange={setCategory} popupMatchSelectWidth={false}
      options={[{ value: '', label: t('全部分类') }, ...categories.map(value => ({ value, label: t(value) || t('其他') }))]} />}
  </>;
  return { groups, filter };
}
