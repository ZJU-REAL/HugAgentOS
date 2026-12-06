import { BookOpen, BotMessageSquare, Cloud, Search, Share2, Star } from 'lucide-react';
import { t } from '../../i18n';
import { usePersonalAgentName } from '../../personalAgentEdition';
import { useKbTab } from '../../routing/subPages';
import { useEditionStore } from '../../stores';
import { useMySpaceStore } from '../../stores/mySpaceStore';
import { NavGroup, NavItem } from '../sidebar/navigation';

/** Pages of My Space, shown in the sidebar. */
export function MySpaceRail() {
  const tab = useMySpaceStore(s => s.tab);
  const setTab = useMySpaceStore(s => s.setTab);
  const assetScope = useMySpaceStore(s => s.assetScope);
  const setAssetScope = useMySpaceStore(s => s.setAssetScope);
  const openSearch = useMySpaceStore(s => s.openSearch);
  const kbTab = useKbTab();
  const multiTenancy = useEditionStore(s => (s.loaded ? !!s.features.multi_tenancy : true));
  const isCE = useEditionStore(s => s.edition === 'ce');
  const agentName = usePersonalAgentName();
  const folder = (scope: typeof assetScope, label: string) => <NavItem sub label={label} active={tab === 'assets' && assetScope === scope}
    onClick={() => { setAssetScope(scope); setTab('assets'); }} />;
  const knowledge = (scope: typeof kbTab, label: string) => <NavItem sub label={label} active={tab === 'kb' && kbTab === scope}
    onClick={() => setTab('kb', scope)} />;

  return <nav className="jx-moduleCategories jx-spaceNavigation" aria-label={t('我的空间')}>
    <NavItem label={t('搜索')} icon={<Search />} onClick={openSearch} />
    <NavGroup label={t('云文档')} icon={<Cloud />} active={tab === 'assets'} onOpen={() => setTab('assets')}>
      {folder('personal', t('个人文件夹'))}
      {multiTenancy && folder('team', t('团队文件夹'))}
    </NavGroup>
    <NavGroup label={t('知识库')} icon={<BookOpen />} active={tab === 'kb'} onOpen={() => setTab('kb')}>
      {!isCE && knowledge('public', t('公共知识库'))}
      {knowledge('private', t('私有知识库'))}
    </NavGroup>
    <NavItem label={t('会话收藏')} icon={<Star />} active={tab === 'favorites'} onClick={() => setTab('favorites')} />
    <NavItem label={t('分享记录')} icon={<Share2 />} active={tab === 'shares'} onClick={() => setTab('shares')} />
    {agentName && <NavItem label={agentName} icon={<BotMessageSquare />} active={tab === 'agent'} onClick={() => setTab('agent')} />}
  </nav>;
}
