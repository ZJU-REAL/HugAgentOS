import { lazy, Suspense, useMemo, useRef, useState, type KeyboardEvent, type RefObject } from 'react';
import { Input, Modal, type InputRef } from 'antd';
import { Search } from 'lucide-react';
import { t } from '../../i18n';
import { useAuthStore } from '../../stores';
import { useSettingsDialogStore } from '../../stores/settingsDialogStore';
import { resolveAvatarUrl } from '../../utils/avatar';
import { canonicalSettingsSection, settingsGroupLabel, settingsGroupOf, settingsKeywords, useSettingsAccess, type SettingsGroup, type SettingsSection } from './sections';

// 各页的实现较大，打开卡片时才加载
const SettingsContent = lazy(() => import('./SettingsPage').then(m => ({ default: m.SettingsSectionContent })));

const GROUP_ORDER: readonly SettingsGroup[] = ['personal', 'access', 'system'];

function matches(section: SettingsSection, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [section.label, ...settingsKeywords(section.id)].some(text => text.toLowerCase().includes(q));
}

function AccountFooter() {
  const user = useAuthStore(s => s.authUser);
  if (!user) return null;
  const name = user.nickname || user.real_name || user.username || t('用户');
  const detail = [user.username !== name ? user.username : '', user.department].filter(Boolean).join(' · ');
  return <footer className="jx-settingsAccount">
    <span className="jx-sideAvatar" aria-hidden="true">{user.avatar_url ? <img src={resolveAvatarUrl(user.avatar_url)} alt="" /> : name.slice(0, 1).toUpperCase()}</span>
    <span><b>{name}</b>{detail && <small>{detail}</small>}</span>
  </footer>;
}

/** 设置卡片：左栏搜索和分组导航，右侧是当前这一页。浮在当前页面上，关掉就回到原处。 */
export function SettingsDialog() {
  const open = useSettingsDialogStore(s => s.open);
  const hide = useSettingsDialogStore(s => s.hide);
  const searchRef = useRef<InputRef>(null);
  // 内容只在打开时挂载（destroyOnHidden）：关着时不探测权限，搜索词随关闭清空
  return <Modal open={open} onCancel={hide} footer={null} centered destroyOnHidden width={1080}
    className="jx-settingsDialog" aria-label={t('设置')}
    // 有鼠标键盘时把焦点放进搜索框；触屏上不主动弹出键盘
    afterOpenChange={isOpen => { if (isOpen && matchMedia('(pointer: fine)').matches) searchRef.current?.focus(); }}>
    <SettingsDialogBody searchRef={searchRef} />
  </Modal>;
}

function SettingsDialogBody({ searchRef }: { searchRef: RefObject<InputRef | null> }) {
  const requested = useSettingsDialogStore(s => s.section);
  const select = useSettingsDialogStore(s => s.select);
  const { sections, ready } = useSettingsAccess();
  const [query, setQuery] = useState('');

  const wanted = requested ? canonicalSettingsSection(requested) : null;
  const known = !!wanted && sections.some(section => section.id === wanted);
  // 权限还没探测完时，模型、外部服务这些页可能还不在清单里，先不退回第一页
  const active = known ? wanted : !wanted || ready ? sections[0]?.id ?? 'profile' : null;

  const visible = useMemo(() => sections.filter(section => matches(section, query)), [sections, query]);
  const groups = useMemo(() => GROUP_ORDER
    .map(group => ({ group, items: visible.filter(section => settingsGroupOf(section.id) === group) }))
    .filter(entry => entry.items.length), [visible]);

  const onSearchKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter' && visible[0]) select(visible[0].id);
  };

  return <div className="jx-settings">
    <aside className="jx-settingsNav">
      <Input ref={searchRef} className="jx-settingsSearch" allowClear prefix={<Search />} placeholder={t('搜索设置')} aria-label={t('搜索设置')}
        value={query} onChange={event => setQuery(event.target.value)} onKeyDown={onSearchKey} />
      <nav className="jx-settingsNavList" aria-label={t('设置')}>
        {groups.map(({ group, items }) => <div key={group} className="jx-settingsNavGroup" role="group" aria-label={settingsGroupLabel(group)}>
          <div className="jx-settingsNavLabel">{settingsGroupLabel(group)}</div>
          {items.map(({ id, label, icon }) => <button key={id} type="button" className={`jx-settingsNavItem${id === active ? ' is-active' : ''}`}
            aria-current={id === active ? 'page' : undefined} onClick={() => select(id)}>
            {icon}<span>{label}</span>
          </button>)}
        </div>)}
        {!groups.length && <p className="jx-settingsNavEmpty">{t('没有匹配的设置')}</p>}
      </nav>
      <AccountFooter />
    </aside>
    <section className="jx-settingsBody" aria-live="polite">
      {active && <Suspense fallback={null}><SettingsContent key={active} section={active} /></Suspense>}
    </section>
  </div>;
}
