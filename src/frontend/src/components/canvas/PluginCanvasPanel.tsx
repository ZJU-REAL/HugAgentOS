import { useCanvasPane, useCanvasPaneId } from './useCanvasPane';
/**
 * Canvas panel for a plugin-contributed view.
 *
 * Replaces what used to be one hard-coded panel per plugin feature. The panel
 * looks the active tab's declaration up in the contribution registry and hands
 * it to the material library (or, for an L2 contribution, to the sandboxed
 * module frame). It contains no knowledge of any particular plugin.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { resourceBinding, type ResourceBinding } from '../../plugin-ui/module/resource';
import { t } from '../../i18n';
import { PluginModuleFrame, PluginView, resolveText } from '../../plugin-ui';

import { usePluginUiStore } from '../../stores/pluginUiStore';
import { useCanvasLauncherStore } from './canvasLauncherStore';
import { CanvasFrame } from './CanvasFrame';
import { CanvasTabBar } from './CanvasTabBar';
import { ViewerContext, ViewerDock, ViewerLoading, ViewerMessage } from '../file/viewer';
import { useCanvasStore, type PluginPanelTarget } from '../../stores/canvasStore';

export function PluginCanvasPanel() {
  const pane = useCanvasPaneId();
  const [headerInset, setHeaderInset] = useState(0);
  const [dock, setDock] = useState<HTMLElement | null>(null);
  const host = useMemo(() => ({ dock }), [dock]);
  const activeTabId = useCanvasPane(s => s.activeTabId);
  const showLauncher = useCanvasLauncherStore(s => s.show);
  const bindNavigation = useCanvasLauncherStore(s => s.bindNavigation);
  const onNavigateReady = useCallback((navigate: ((url: string) => Promise<void>) | null) => {
    if (activeTabId) bindNavigation(activeTabId, navigate);
  }, [activeTabId, bindNavigation]);
  const target = useCanvasPane((state) => state.pluginTarget);
  const openPluginView = useCanvasPane((state) => state.openPluginView);
  const updatePluginView = useCanvasPane((state) => state.updatePluginView);
  const findCanvas = usePluginUiStore((state) => state.findCanvas);
  const findModule = usePluginUiStore((state) => state.findModule);

  const canvas = target ? findCanvas(target.slug, target.canvasId) : null;
  const requestedModule = target && !canvas ? findModule(target.slug, target.canvasId) : null;
  const binding = resourceBinding(target?.output, requestedModule?.contribution);
  // A tool name can be shared by multiple installed sources. Its returned
  // resource chooses the exact registered declaration, never the first name.
  const module = binding ? findModule(binding.slug, binding.module_id) : requestedModule;
  useEffect(() => {
    if (binding && module && target
        && (target.slug !== binding.slug || target.canvasId !== binding.module_id)) {
      bindCanvasResourceSource(binding, activeTabId);
    }
  }, [binding, module, target, activeTabId]);

  const embeddedHeader = module?.contribution.canvas_header === 'module';

  const title = target
    ? target.title || resolveText(canvas?.contribution.title ?? module?.contribution.title) || t('插件视图')
    : t('插件视图');

  const body = (() => {
    if (!target) return <ViewerMessage text={t('暂无内容')} />;
    if (target.status === 'loading') return <ViewerLoading text={t('正在打开{name}', { name: title })} />;
    if (target.status === 'error') return <ViewerMessage text={target.error || t('加载失败')} />;
    if (module) {
      return (
        <PluginModuleFrame
          onNewTab={() => showLauncher(pane)}
          onNavigateReady={onNavigateReady}
          slug={module.slug}
          module={module.contribution}
          canvasHeaderInset={embeddedHeader ? headerInset : 0}
          payload={target.output}
          toolName={target.toolName}
          onOpenCanvas={(canvasId) => runForCurrentCanvas(activeTabId, target,
            () => openPluginView({ ...target, slug: module.slug, canvasId }))}
        />
      );
    }
    if (!canvas) {
      // The contributing plugin was disabled or uninstalled while its tab was
      // open — say so instead of rendering an empty shell.
      return <ViewerMessage text={t('插件已停用或卸载')} />;
    }
    return (
      <PluginView
        slug={target.slug}
        view={canvas.contribution.view}
        map={canvas.contribution.map}
        actions={canvas.contribution.actions}
        options={canvas.contribution.options}
        unwrapKeys={canvas.contribution.unwrap}
        output={target.output}
        toolName={target.toolName}
        viewTitle={resolveText(canvas.contribution.title)}
        onTitle={(parsedTitle) => {
          // 结果里解析出真正的标题后回写页签，别停在画布声明的通用名上
          if (parsedTitle && parsedTitle !== target.title) runForCurrentCanvas(activeTabId, target,
            () => updatePluginView({ title: parsedTitle }));
        }}
        onOpenCanvas={(canvasId) =>
          runForCurrentCanvas(activeTabId, target,
            () => openPluginView({ ...target, canvasId, status: 'success' }))
        }
      />
    );
  })();

  return <CanvasFrame label={title} className={`jx-canvas--plugin${embeddedHeader ? ' jx-canvas--moduleHeader' : ''}`}
    tabBar={<CanvasTabBar controlsOnly={embeddedHeader} onWidthChange={setHeaderInset} />}>
    {module ? body : <ViewerContext value={host}>
      <div className="jx-canvas-body">{body}</div>
      <div className="jx-canvas-dock"><ViewerDock slotRef={setDock} label={title} /></div>
    </ViewerContext>}
  </CanvasFrame>;
}

function bindCanvasResourceSource(resource: ResourceBinding, tabId?: string | null) {
  useCanvasStore.getState().updatePluginView({
    resource, slug: resource.slug, canvasId: resource.module_id,
  }, tabId);
}

function runForCurrentCanvas(
  tabId: string | null, target: PluginPanelTarget, action: () => void,
) {
  const state = useCanvasStore.getState();
  const tab = state.tabs.find(tab => tab.id === tabId);
  if (Object.values(state.paneTabs).includes(tabId) && tab?.kind === 'plugin' && tab.target === target) action();
}
