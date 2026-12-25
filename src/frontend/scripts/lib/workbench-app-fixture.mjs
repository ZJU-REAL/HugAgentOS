import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { withFixturePage } from './browser-harness.mjs';

const WORKLET_URL_PLUGIN = {
  name: 'worklet-url',
  setup(b) {
    b.onResolve({ filter: /\?url$/ }, () => ({ path: 'worklet', namespace: 'voice' }));
    b.onLoad({ filter: /.*/, namespace: 'voice' }, () => ({ contents: 'export default "/capture.worklet.js"', loader: 'js' }));
  },
};

const DEFAULT_WORKBENCH_PROJECT = {
  project_id: 'project-one', name: 'Research project', description: 'Fixture project',
  kind: 'personal', favorite: false, owner_type: 'user', created_at: '2026-10-01T10:00:00Z',
};
const DEFAULT_WORKBENCH_TASK = {
  task_id: 'task-one', name: 'Daily report', status: 'active',
  task_type: 'prompt', schedule_type: 'recurring', cron_expression: '0 9 * * *',
};
/** The project and automation the fixture API serves, for tests that extend them. */
export const workbenchRecords = () => ({ project: { ...DEFAULT_WORKBENCH_PROJECT }, task: { ...DEFAULT_WORKBENCH_TASK } });
const user = { user_id: 'wb-user', username: 'tester', lab_enabled: true, sites_enabled: true, allowed_apps: null };
const sessions = [
  { chat_id: 'ordinary', title: 'Ordinary saved chat', created_at: '2026-10-01T10:00:00Z', metadata: {}, messages: [] },
  { chat_id: 'project-chat', title: 'Project saved chat', created_at: '2026-10-02T10:00:00Z', project_id: 'project-one', metadata: {}, messages: [] },
  { chat_id: 'task-chat', title: 'Task saved chat', created_at: '2026-10-03T10:00:00Z', metadata: { automation_task_id: 'task-one', automation_run: true }, messages: [] },
];

export function withWorkbenchAppFixture(
  { name, origin, extraImports = '', extraWorkbenchApi = '', extraApps = [], onApi, serveIcons = false },
  fn,
) {
  return withFixturePage({
    name, origin, viewport: { width: 1440, height: 1000 }, splitting: true, plugins: [WORKLET_URL_PLUGIN],
    loader: { '.css': 'css', '.svg': 'dataurl', '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl' },
    svgBody: null, fallbackApi: false,
    contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { RouterProvider } from 'react-router';
import { createAppRouter } from './src/routing/routes';
import { AppThemeProvider } from './src/AppThemeProvider';
import { bindRouter, navigateTo } from './src/routing/navigation';
import { useSidebarLayoutStore } from './src/stores/sidebarLayoutStore';
import { useAuthStore } from './src/stores/authStore';
import { useDeploymentModeStore } from './src/stores/deploymentModeStore';
${extraImports}
import './src/styles/index';
window.__workbench = {
  ${extraWorkbenchApi}
  permissions: apps => useAuthStore.setState({authUser:{...useAuthStore.getState().authUser,allowed_apps:apps}}),
  open: path => navigateTo(path),
  layout: layout => useSidebarLayoutStore.setState({layout}),
  availability: (lab, local) => {
    useAuthStore.setState({authUser: {...useAuthStore.getState().authUser, lab_enabled: lab}});
    useDeploymentModeStore.setState({provisionMode: local ? "local_only" : "web"});
  },
  desktop: on => useDeploymentModeStore.setState({isDesktop:on,provisionMode:on?'dual':'cloud',activeLocal:false}),
};
const router = createAppRouter();
bindRouter(router);
createRoot(document.getElementById('root')).render(<AppThemeProvider><RouterProvider router={router} /></AppThemeProvider>);
`,
    beforeGoto: async ({ page }) => { await page.addInitScript(() => localStorage.setItem('jx_lang', 'zh-CN')); },
    onRoute: async (url, route) => {
      if (!url.pathname.startsWith('/api/')) {
        if (url.pathname.startsWith('/home/') || (serveIcons && url.pathname.startsWith('/icons/'))) {
          const body = await readFile(resolve('public', decodeURIComponent(url.pathname.slice(1)))).catch(() => null);
          if (body) return route.fulfill({ contentType: url.pathname.endsWith('.svg') ? 'image/svg+xml' : 'image/png', body });
          return serveIcons ? route.fulfill({ status: 404 }) : route.fulfill({ contentType: 'image/svg+xml', body: Buffer.from('<svg xmlns="http://www.w3.org/2000/svg"/>') });
        }
        return false;
      }
      const path = url.pathname.slice(4);
      if (onApi) {
        const custom = await onApi(path, url, route);
        if (custom === 'HANDLED') return;
        if (custom !== undefined) return route.fulfill({ json: { code: 10000, data: custom } });
      }
      let data = [];
      if (path === '/v1/workbench/catalog') {
        data = {
          origin: { kind: 'cloud', id: 'a'.repeat(32) }, revision: 'fixture-1', policy: { revision: 0, defaultPinned: [], forced: [] },
          items: [
            ...['chat', 'projects', 'my_space', 'ability_center', 'app_center', 'automation', 'sites', 'lab', 'settings', 'docs'].map((id) => ({
              applicationKey: 'builtin:' + id, revision: 1, enabled: true, declaration: { schemaVersion: '1.0.0', id, title: id, target: { kind: 'builtin', componentId: id } },
              availability: { available: true, reason: null }, navigation: { defaultPinned: false, forced: false },
            })),
            { applicationKey: 'builtin:plan_mode', revision: 1, enabled: true, declaration: { schemaVersion: '1.0.0', id: 'plan_mode', title: '计划模式', target: { kind: 'command', commandId: 'enter_plan' } }, availability: { available: true, reason: null }, navigation: { defaultPinned: false, forced: false } },
            ...extraApps,
          ],
        };
      } else if (path.includes('plan_mode/launch')) data = { applicationKey: 'builtin:plan_mode', target: { kind: 'command', commandId: 'enter_plan' } };
      else if (path === '/v1/auth/session/check' || path === '/v1/me') data = user;
      else if (path.endsWith('/preferences')) data = { sidebar_layout: 'modern' };
      else if (path === '/v1/meta/edition') data = { edition: 'ee', features: { multi_tenancy: true } };
      else if (path === '/v1/catalog') data = { skills: [], agents: [], mcp: [], kb: [] };
      else if (path === '/v1/content/page-config' || path === '/v1/content/app-config') data = {};
      else if (path === '/v1/content/docs') data = { updates: [], capabilities: [] };
      else if (path === '/v1/chats') data = { items: sessions, pagination: { page: 1, page_size: 100, total_items: 3, has_next: false } };
      else if (path.endsWith('/messages')) data = { items: [{ message_id: 'message-' + path.split('/')[3], role: 'user', content: 'Saved message ' + path.split('/')[3], created_at: '2026-10-02T10:00:00Z', chat_seq: 1 }], pagination: { has_next: false } };
      else if (sessions.some((s) => path === '/v1/chats/' + s.chat_id)) data = sessions.find((s) => path.endsWith('/' + s.chat_id));
      else if (path.endsWith('/active-run')) data = { active: false };
      else if (path === '/v1/projects') data = { items: [DEFAULT_WORKBENCH_PROJECT], pagination: { has_next: false } };
      else if (path === '/v1/projects/project-one') data = DEFAULT_WORKBENCH_PROJECT;
      else if (path === '/v1/automations') data = [DEFAULT_WORKBENCH_TASK];
      else if (path === '/v1/automations/task-one') data = DEFAULT_WORKBENCH_TASK;
      else if (path === '/v1/automations/task-one/runs') data = [{ run_id: 'run-one', task_id: 'task-one', chat_id: 'task-chat', status: 'success' }];
      else if (path === '/v1/plugins/installed') data = { items: [] };
      return route.fulfill({ json: { code: 10000, data } });
    },
  }, async (ctx) => {
    try { return await fn(ctx); } catch (error) {
      await ctx.page.screenshot({ path: resolve(ctx.output, 'failure.png'), animations: 'disabled' });
      console.error('URL', ctx.page.url(), 'ERRORS', ctx.errors, 'UI', (await ctx.page.locator('body').innerText()).slice(-3500));
      throw error;
    }
  });
}
