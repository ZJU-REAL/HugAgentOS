import { ChatSlot } from '../customization/ChatCustomization';
import {WorkspaceRuntime} from '../workbench/WorkspaceRuntime';
import {ActivityPanel} from '../workbench/ActivityPanel';
import { SettingsDialog } from './settings/SettingsDialog';
import {navigateTo} from '../routing/navigation';
import { useLocation } from 'react-router';
import { AnimatePresence } from 'motion/react';
import { WorkspaceApplication } from '../workbench/WorkspaceApplication';
import { ApplicationAccess } from '../workbench/ApplicationAccess';
import { useChatStore } from '../stores/chatStore';
import { useAuthStore } from '../stores/authStore';
import { usePersonalAgentAvailable } from '../personalAgentEdition';
import {
  Button,
  Layout,
  Modal,
} from 'antd';
import 'highlight.js/styles/github.css';
import { lazy, Suspense, useEffect, useRef, useState, type AnimationEvent, type CSSProperties } from 'react';
import { t } from '../i18n';

/* styles loaded via styles/index.ts in main.tsx */
import { useRunMonitorStore } from '../stores/runMonitorStore';
import { builtinPages } from '../applicationComposition';
import { WorkbenchPage } from '../workbench/WorkbenchPage';
import { AuthExpiredModal, ImagePreview } from './common';
import { SearchModal, Sidebar } from './sidebar';
import { ToolResultPanel } from './tool';
import { WorkspaceHeader } from './WorkspaceHeader';

import type { useAppController } from '../hooks/useAppController';
import { SlidePanel } from './common/SlidePanel';
import { usePaneOcclusion } from '../hooks/usePaneOcclusion';
import PanelLoadingSkeleton from './common/PanelLoadingSkeleton';
import { ProjectHeaderSkeleton, ProjectsSkeleton, ProjectWorkspaceRailSkeleton } from './projects/ProjectSkeletons';
const ProjectHeader = lazy(() => import('./projects/ProjectHeader'));
const ProjectWorkspaceRail = lazy(() => import('./projects/ProjectWorkspaceRail'));
// The canvas and file preview are only needed once something is opened in them: keep them out of
// the boot bundle and fetch them while the browser is idle, so the first open does not wait.
// The run monitor rail likewise only opens inside a conversation.
const loadRightSidebarPanel = () => import('./canvas/RightSidebarPanel').then(m => ({ default: m.RightSidebarPanel }));
const loadRunMonitorRail = () => import('./monitor/RunMonitorRail').then(m => ({ default: m.RunMonitorRail }));
const RightSidebarPanel = lazy(loadRightSidebarPanel);
const RunMonitorRail = lazy(loadRunMonitorRail);
function preloadWhenIdle() {
  const idle = window.requestIdleCallback ?? ((callback: () => void) => window.setTimeout(callback, 2000));
  idle(() => { void loadRunMonitorRail(); void loadRightSidebarPanel(); });
}
const { Content } = Layout;
export function AppWorkspace({ state }: { state: ReturnType<typeof useAppController> }) {
  const { handleNewChat, handleNewProjectChat, deleteChat, toggleChatPinned, toggleChatFavorite, startRenameChat, commitRenameChat, exportChatRecord, handleSelectChat, handleSetPanel, siderCollapsed, setSiderCollapsed, handleSelectSearchResult, canvasFullscreen, canvasPanelWidth, canvasOpen, chatSurface, isEmptyChat, panel, overviewProjectId, toolResultPanel, rightSidebarView, detailModal, setDetailModal } = state;
  const chatHasMessages = useChatStore(s => (s.store.chats[s.currentChatId]?.messages.length ?? 0) > 0);
  const personalAgentAvailable = usePersonalAgentAvailable();
  const authUserLoaded = useAuthStore(s => s.authUser != null);
  useEffect(() => {
    // Preserve the module's own permission contract and existing revoked-route fallback.
    if (panel === 'personal_agent' && authUserLoaded && !personalAgentAvailable) handleSetPanel('chat');
  }, [panel, authUserLoaded, personalAgentAvailable, handleSetPanel]);
  useEffect(preloadWhenIdle, []);
  const location = useLocation();
  const generic = location.pathname.startsWith('/apps');
  const moduleSurface = !chatSurface && !generic && panel !== 'personal_agent';
  const moduleScrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (moduleSurface && moduleScrollRef.current) moduleScrollRef.current.scrollTop = 0;
  }, [location.pathname, moduleSurface]);
  // The panel's entrance rise pushes a full-height panel 6px past the viewport; hide the
  // scrollbar until it settles (the stable gutter keeps the width unchanged).
  const [settledPanel, setSettledPanel] = useState<string | null>(null);
  const panelEntering = settledPanel !== panel;
  const settlePanel = (event: AnimationEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget) setSettledPanel(panel);
  };
  useEffect(() => {
    // Fallback when animationend never fires (e.g. the panel is hidden mid-animation).
    const timer = setTimeout(() => setSettledPanel(panel), 400);
    return () => clearTimeout(timer);
  }, [panel]);
  const showProjectOverview = !generic && !!overviewProjectId;
  const { paneRef, hidden: paneHidden } = usePaneOcclusion(canvasOpen, canvasFullscreen);
  const runMonitorAvailable = chatSurface && !isEmptyChat && !generic && !showProjectOverview;
  const runMonitorOpen = useRunMonitorStore((s) => s.open);
  const showRunMonitor = runMonitorAvailable && runMonitorOpen;
  // The rail only fits beside an unobstructed conversation column; with a side panel open it is hidden by layout.
  const showRunMonitorToggle = runMonitorAvailable && !toolResultPanel;
  return (
    <Layout className="jx-appShell" style={{ height: '100%' }}>
      <ChatSlot name="sidebar"><Sidebar
        onNewChat={handleNewChat}
        onNewProjectChat={handleNewProjectChat}
        onDeleteChat={deleteChat}
        onTogglePinned={toggleChatPinned}
        onToggleFavorite={toggleChatFavorite}
        onStartRename={startRenameChat}
        onCommitRename={commitRenameChat}
        onExportChat={(id) => void exportChatRecord(id)}
        onSelectChat={handleSelectChat}
        onSetPanel={handleSetPanel}
      /></ChatSlot>
      {!siderCollapsed && (
        <button
          type="button"
          className="jx-mobileSidebarBackdrop"
          onClick={() => setSiderCollapsed(true)}
          aria-label={t('关闭侧边栏')}
        />
      )}

      {/* Global search modal: triggered by the search button / ⌘K / Ctrl+K */}
      <SearchModal
        onNewChat={handleNewChat}
        onSelectChat={handleSelectChat}
        onSelectSearchResult={handleSelectSearchResult}
      />

      <Layout className={`jx-appMainLayout${canvasFullscreen ? ' is-canvasFullscreen' : ''}`} style={{ '--jx-canvas-preferred-width': canvasPanelWidth ? `${canvasPanelWidth}px` : undefined } as CSSProperties}>
        <div ref={paneRef} inert={paneHidden} aria-hidden={paneHidden || undefined} className={`jx-primaryPane${canvasOpen ? ' is-canvasOpen' : ''}${chatSurface ? ' is-chatSurface' : ''}${showRunMonitorToggle ? ' has-runMonitorToggle' : ''}`}>
          <WorkspaceHeader state={state} showRunMonitorToggle={showRunMonitorToggle} />



          <div className={`jx-mainRow${showProjectOverview ? ' jx-mainRow--project' : ''}`}>
            {/* The run monitor floats over this column's right edge, so side panels
              * opening beside it (run timeline, tool result, prompt hub) narrow the
              * column instead of sliding under the rail. */}
            <div className={`jx-conversationColumn${showRunMonitor ? ' jx-conversationColumn--runMonitor' : ''}`}>
              <Content ref={moduleScrollRef} className={`jx-content${moduleSurface ? ' jx-content--moduleSurface' : ''}${chatSurface ? ' jx-content--chatSurface' : ''}${chatSurface && chatHasMessages ? ' jx-content--messageSurface' : ''}${panelEntering ? ' jx-content--panelEntering' : ''}`}>
                {/* Unified panel-switch entrance (fade+rise, enter-only to stay responsive); key=panel:
                * switching chats within the chat panel does not replay it. One-way entrance
                * needs no motion — CSS primitives suffice. */}
                <ActivityPanel onOpen={key=>navigateTo('/apps/'+encodeURIComponent(key))}/>
                <WorkspaceRuntime />
                <div
                  key={panel}
                  className={`jx-panel jx-anim-fadeInUp${moduleSurface ? ' jx-panel--moduleSurface' : ''}`}
                  data-panel={panel}
                  onAnimationEnd={settlePanel}
                  style={{ '--fadeInUp-distance': '6px', animationDuration: '180ms' } as React.CSSProperties}
                >
                  {overviewProjectId && (
                    <Suspense fallback={<ProjectHeaderSkeleton />}><ProjectHeader key={overviewProjectId} projectId={overviewProjectId} /></Suspense>
                  )}
                  {generic ? <WorkspaceApplication /> : <ApplicationAccess id={chatSurface ? 'chat' : panel}>
                  <WorkbenchPage
                    registry={builtinPages}
                    applicationId={chatSurface ? 'chat' : panel}
                    context={{ state, paneHidden }}
                    fallback={panel === 'projects' ? <ProjectsSkeleton /> : <PanelLoadingSkeleton />}
                  />
                  </ApplicationAccess>}
                </div>
              </Content>
              <AnimatePresence initial={false}>{showRunMonitor && <Suspense key="runMonitor" fallback={null}><RunMonitorRail /></Suspense>}</AnimatePresence>
            </div>
            {overviewProjectId && !canvasOpen && (
              <Suspense fallback={<ProjectWorkspaceRailSkeleton />}>
                <ProjectWorkspaceRail key={overviewProjectId} projectId={overviewProjectId} />
              </Suspense>
            )}
            <SlidePanel show={!!toolResultPanel && !canvasOpen && chatSurface} panelKey="tool-result-panel" x={20} duration={0.22}>
              <ToolResultPanel />
            </SlidePanel>
          </div>
        </div>

        <SlidePanel
          show={canvasOpen}
          panelKey="canvas"
          className={`jx-canvasPanelSlot${rightSidebarView === 'file' ? '' : ' jx-rightSidebarSlot'}${canvasFullscreen ? ' is-fullscreen' : ''}`}
          x={30}
          duration={0.28}
        >
          <Suspense fallback={null}><RightSidebarPanel /></Suspense>
        </SlidePanel>
      </Layout>

      {/* Global modals */}
      <Modal
        title={detailModal?.title}
        open={!!detailModal}
        onCancel={() => setDetailModal(null)}
        footer={<Button onClick={() => setDetailModal(null)}>{t('关闭')}</Button>}
        width={640}
        className="jx-detailModal"
        destroyOnHidden
      >
        {detailModal?.body}
      </Modal>

      <SettingsDialog />
      <ImagePreview />
      <AuthExpiredModal />
    </Layout>
  );
}
