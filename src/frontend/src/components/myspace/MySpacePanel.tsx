import { Suspense, useEffect } from 'react';
import { AgentWorkspaceView } from '../../personalAgentEdition';
import { useMySpaceTab } from '../../routing/subPages';
import { useCatalogStore, useChatStore, useEditionStore } from '../../stores';
import { useMySpaceStore } from '../../stores/mySpaceStore';
import { KnowledgePage } from '../kb/KnowledgePage';
import { AgentWorkspaceSkeleton } from '../personal-agent/workspace/AgentWorkspaceSkeleton';
import { ShareRecordsPage } from '../share';
import { MySpaceSearchModal } from './MySpaceSearchModal';
import { SpaceFavorites } from './SpaceFavorites';
import { SpaceFileBrowser } from './SpaceFileBrowser';
import { useSpaceCanvas } from './useSpaceCanvas';

export function MySpacePanel() {
  const tab = useMySpaceTab();
  const assetScope = useMySpaceStore(state => state.assetScope);
  const syncTab = useMySpaceStore(state => state.syncTab);
  const teams = useEditionStore(state => state.loaded ? !!state.features.multi_tenancy : true);
  const kind = teams ? assetScope : 'personal';
  useEffect(() => { if (useMySpaceStore.getState().tab !== tab) syncTab(tab); }, [tab, syncTab]);
  const openFile = useSpaceCanvas();
  return <>
    {tab === 'assets' ? <SpaceFileBrowser key={kind} kind={kind} />
      : tab === 'favorites' ? <SpaceFavorites />
      : tab === 'kb' ? <KnowledgePage />
      : tab === 'shares' ? <ShareRecordsPage />
      : <Suspense fallback={<AgentWorkspaceSkeleton />}><AgentWorkspaceView /></Suspense>}
    <MySpaceSearchModal onOpenChat={id => { useChatStore.getState().setCurrentChatId(id); useCatalogStore.getState().setPanel('chat'); }} onPreviewFile={openFile} />
  </>;
}
