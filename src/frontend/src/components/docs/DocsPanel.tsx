import { Button } from 'antd';
import { useShallow } from 'zustand/react/shallow';
import { t } from '../../i18n';
import { useUIStore } from '../../stores';
import type { UpdateFilter } from '../../stores/uiStore';
import { Blank, Page } from '../ui';
import '../../styles/updates.css';

const FILTERS: UpdateFilter[] = ['全部', '模型迭代', '信息处理', '应用上新', '体验优化'];

/** 更新记录：按时间往下排，可以只看一类。 */
export default function DocsPanel() {
  const { activeUpdateFilter: filter, setActiveUpdateFilter: setFilter, featureUpdates } = useUIStore(useShallow(state => ({
    activeUpdateFilter: state.activeUpdateFilter, setActiveUpdateFilter: state.setActiveUpdateFilter, featureUpdates: state.featureUpdates,
  })));
  const updates = filter === '全部' ? featureUpdates : featureUpdates.filter(entry => entry.category === filter);
  return <Page width="set" title={t('更新记录')} className="jx-updates">
    <div className="jx-updateFilters" role="group" aria-label={t('筛选')}>{FILTERS.map(item => <Button key={item} aria-pressed={item === filter} className={item === filter ? 'is-on' : undefined}
      onClick={() => setFilter(item)}>{t(item)}</Button>)}</div>
    {updates.length ? <ol>{updates.map((entry, index) => <li key={index}>
      <time>{entry.date}<small>{entry.year}</small></time>
      <div><h2>{entry.title}<small>{t(entry.category)}</small></h2><p>{entry.desc}</p></div>
    </li>)}</ol> : <Blank inline title={t('暂无更新记录')} />}
  </Page>;
}
