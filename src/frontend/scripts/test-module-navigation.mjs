import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { withFixturePage } from './lib/browser-harness.mjs';
const catalog = {skills:[{id:'skill-one',name:'Writing skill',desc:'Write clear reports',enabled:true,owner:'self'}],agents:[],mcp:[{id:'connector-one',name:'Drive connector',desc:'Read team documents',enabled:true,owner:'self'}],kb:[]};
const plugin = {install_id:'plugin-one',slug:'automation',name:'Report plugin',description:'Build and export useful reports',icon:'',enabled:true,source:'marketplace',components:[],created_at:'2026-09-30T10:00:00Z'};
const agent = {agent_id:'agent-one',name:'Research agent',description:'Find sources and compare evidence',system_prompt:'',avatar:null,owner_type:'user',is_enabled:true,extra_config:{},created_at:'2026-09-30T10:00:00Z'};
const liveSession = {chat_id:'live-task-chat',title:'[自动化] Live task conversation',created_at:'2026-09-30T12:00:00Z',updated_at:'2026-09-30T12:00:00Z',metadata:{automation_task_id:'task-one',automation_run:true}};
const liveSessions=[liveSession,
 {chat_id:'normal-one',title:'Normal conversation',created_at:'2026-09-30T10:00:00Z',metadata:{}},
 {chat_id:'task-chat',title:'Task execution',created_at:'2026-09-30T10:00:00Z',metadata:{automation_task_id:'task-one',automation_run:true}},
 {chat_id:'setup-chat',title:'Unfinished setup',created_at:'2026-09-30T10:00:00Z',metadata:{automation_task_id:'new'}},
];
const task = {task_id:'task-one',name:'Daily report',status:'active',task_type:'prompt',schedule_type:'recurring',cron_expression:'0 9 * * *',created_at:'2026-09-30T10:00:00Z'};
const origin = 'http://127.0.0.1:5199';
await withFixturePage({
  name: 'module-navigation', origin, splitting: true, viewport: { width: 1440, height: 1000 }, logPageErrors: true,
  goto: false, initScript: () => localStorage.setItem('jx_lang', 'zh-CN'),
  extra: { alias: { react: resolve('node_modules/react'), 'react-dom': resolve('node_modules/react-dom') } },
  loader: { '.css': 'css', '.svg': 'dataurl', '.woff2': 'dataurl', '.woff': 'dataurl', '.ttf': 'dataurl' },
  plugins: [{ name: 'worklet-url', setup(b) { b.onResolve({ filter: /\?url$/ }, () => ({ path: 'worklet', namespace: 'voice' })); b.onLoad({ filter: /.*/, namespace: 'voice' }, () => ({ contents: 'export default "/capture.worklet.js"', loader: 'js' })); } }],
  contents: `
import { createRoot } from 'react-dom/client';
import { useEffect } from 'react';
import { createBrowserRouter,RouterProvider,Outlet,useLocation } from 'react-router';
import { Layout } from 'antd';
import { AppThemeProvider } from './src/AppThemeProvider';
import { Sidebar } from './src/components/sidebar/Sidebar';
import { deleteConversation } from './src/utils/conversationDeletion';
import { AbilityCenterPage } from './src/components/catalog/AbilityCenterPage';
import { useAppBootstrap } from './src/hooks/useAppBootstrap';
import { useChatSearch } from './src/hooks/useChatSearch';
import { SearchModal } from './src/components/sidebar/SearchModal';
import { useTaskNotificationStore } from './src/stores/taskNotificationStore';
import { usePanel } from './src/routing/usePanel';
import { bindRouter,chatIdFromPath,isConversationPath,navigateTo } from './src/routing/navigation';
import { readComposer } from './src/stores/composerStore';
import { useChatStore,useCatalogStore,useAuthStore,useUIStore,useEditionStore } from './src/stores';
import './src/styles/index';
import './src/routing/RouteSync';
useAuthStore.setState({authUser:{user_id:'test-user',username:'tester',lab_enabled:true},authChecking:false});
useCatalogStore.setState({catalog:${JSON.stringify(catalog)},catalogLoading:false});
useEditionStore.setState({loaded:true,features:{multi_tenancy:true},edition:'ee'});
const chat = (id,title,extra={}) => ({id,title,createdAt:1,updatedAt:1,messages:[{role:'user',content:'hello'}],...extra});
useChatStore.setState({chatsLoading:false,currentUserId:'test-user',currentChatId:'normal-one',backendSessionIds:new Set(['normal-one','task-chat']),store:{chats:{'normal-one':chat('normal-one','Normal conversation'),'task-chat':chat('task-chat','Task execution',{automationTaskId:'task-one',automationRun:true}),'setup-chat':chat('setup-chat','Unfinished setup',{automationTaskId:'new'})},order:['normal-one','task-chat','setup-chat']}});
const actions = {onNewChat:()=>useChatStore.getState().newChat(),onNewProjectChat:()=>{},onDeleteChat:deleteConversation,onTogglePinned:()=>{},onToggleFavorite:()=>{},onStartRename:()=>{},onCommitRename:()=>{},onExportChat:()=>{},onSelectChat:id=>useChatStore.getState().setCurrentChatId(id),onSetPanel:(panel,sub)=>useCatalogStore.getState().setPanel(panel,sub)};
function Shell(){useAppBootstrap(isConversationPath());useChatSearch(); const panel=usePanel();const location=useLocation();useEffect(()=>{const id=chatIdFromPath(location.pathname);if(id)useChatStore.getState().adoptChatFromUrl(id);},[location.pathname]);return <Layout className="jx-appShell" style={{height:'100vh'}}><Sidebar {...actions}/><SearchModal onNewChat={actions.onNewChat} onSelectChat={actions.onSelectChat} onSelectSearchResult={item=>actions.onSelectChat(item.id)}/><main className="jx-panel" style={{flex:1,minWidth:0,overflow:'auto'}}><button aria-label="Open navigation" onClick={()=>useUIStore.getState().setSiderCollapsed(false)}>Menu</button>{panel==='ability_center'?<AbilityCenterPage/>:<Outlet/>}</main></Layout>;}
const router=createBrowserRouter([{path:'/',element:<Shell/>,children:[{index:true,element:<p>Workspace</p>},{path:'*',element:<p>Module content</p>}]}]);bindRouter(router);
window.__navigation={finishTaskRun:()=>useTaskNotificationStore.getState().observe([{key:'chat:task-chat',id:'run-task',messageId:'task-answer',status:'completed',startedAt:Date.parse('2026-09-30T10:00:00Z'),updatedAt:Date.parse('2026-09-30T10:01:00Z'),read:false}]),readTaskRun:()=>useTaskNotificationStore.getState().markSeen('chat:task-chat','run-task',false),selectTask:()=>useChatStore.getState().setCurrentChatId('task-chat'),unresolvedTask:()=>{useChatStore.getState().adoptChatFromUrl('unresolved-task-chat');navigateTo('/automation/task-one/conversations/unresolved-task-chat');},theme:mode=>useUIStore.getState().setThemeMode(mode),loaded:id=>!!useChatStore.getState().store.chats[id],owner:id=>useChatStore.getState().store.chats[id]?.automationTaskId,plugin:()=>readComposer().activePlugin};
createRoot(document.getElementById('root')).render(<AppThemeProvider><RouterProvider router={router}/></AppThemeProvider>);
`,
  beforeGoto: async ({ page, output }) => { await page.route(origin + '/**', async route => {
  const url=new URL(route.request().url());
  if(url.pathname.endsWith('.js')||url.pathname.endsWith('.css'))return route.fulfill({contentType:url.pathname.endsWith('.css')?'text/css':'text/javascript',body:await readFile(resolve(output,url.pathname.slice(1)))});
  if(url.pathname.startsWith('/home/')){const body=await readFile(resolve('public',decodeURIComponent(url.pathname.slice(1)))).catch(()=>null);return body?route.fulfill({contentType:'image/svg+xml',body}):route.fulfill({status:404});}
  if(url.pathname.startsWith('/api/')){
   let data=[];
   if(url.pathname==='/api/v1/workbench/catalog') data={items:[],policy:{revision:0,defaultPinned:[],forced:[]}};
   if(url.pathname==='/api/v1/chats' && route.request().method()==='GET')data={items:liveSessions,pagination:{page:1,page_size:100,total_items:liveSessions.length,has_next:false}};
   if(url.pathname==='/api/v1/catalog')data=catalog;
   if(url.pathname==='/api/v1/agents')data=[agent];
   if(url.pathname==='/api/v1/agents/available-resources')data={skills:[],mcp_servers:[],plugins:[],ontology_tags:[]};
   if(url.pathname==='/api/v1/plugins/installed')data={items:[plugin]};
   if(url.pathname.startsWith('/api/v1/plugins/installed/')&&url.pathname.endsWith('/detail'))data={...plugin,skills:[],mcp:[]};
   if(url.pathname.includes('/plugin-upgrades/'))data={status:'current',addedPermissions:[],stateSchemaChanges:[]};
   if(url.pathname==='/api/v1/automations')data=[task];
   if(url.pathname==='/api/v1/chats' && route.request().method()==='POST')data={chat_id:'created-setup',title:'新建定时任务',created_at:'2026-09-30T10:00:00Z',metadata:JSON.parse(route.request().postData()).metadata};
   if(url.pathname==='/api/v1/chats/search')data={items:[{chat_id:'task-chat',title:'Search task execution',created_at:'2026-09-30T10:00:00Z',metadata:{automation_task_id:'task-one',automation_run:true}}],total:1};
   if(url.pathname==='/api/v1/automations/task-one/runs')data=[{run_id:'run-other',chat_id:'other-chat',status:'success'}];
   if(url.pathname.includes('/edition'))data={edition:'ee',features:{multi_tenancy:true}};
   return route.fulfill({json:{code:10000,data}});
  }
  return route.fulfill({contentType:'text/html',body:'<html><head><link rel="stylesheet" href="/fixture.css"></head><body><div id="root"></div><script type="module" src="/fixture.js"></script></body></html>'});
 });
 },
}, async ({ page, output, errors }) => {
try {
 await page.goto(origin+'/');
 await page.getByText('Normal conversation',{exact:true}).waitFor({timeout:7000});
 assert.equal(await page.locator('.jx-moduleSidebar').getByText('Task execution',{exact:true}).count(),0,'普通会话列表不混入任务结果');
 await page.evaluate(()=>window.__navigation.finishTaskRun());
 const taskBadge=page.locator('.jx-moduleRail').getByRole('button',{name:'定时任务',exact:true}).locator('.jx-navDot');
 await taskBadge.waitFor({timeout:7000});
 assert.equal(await page.locator('.jx-moduleRail').getByRole('button',{name:'我的空间',exact:true}).locator('.jx-navDot').count(),0,'我的空间不再有通知角标');
 await page.evaluate(()=>window.__navigation.readTaskRun());
 await taskBadge.waitFor({state:'detached'});
 await page.getByRole('button',{name:'能力中心',exact:true}).click();
 const categories=page.locator('.jx-moduleCategories');
 await categories.getByRole('button',{name:'智能体',exact:true}).waitFor();
 assert.deepEqual(await categories.locator('button').allTextContents(),['智能体','技能','连接器','插件']);
 assert.equal(await categories.locator('svg').count(),4,'四类能力都有图标');
 assert.equal(await page.locator('.jx-moduleCollapse').count(),0,'删除底部收起按钮');
 await page.evaluate(()=>window.__navigation.theme('light'));
 await page.getByRole('button',{name:'更多',exact:true}).click();
 await page.getByRole('menuitem',{name:'项目',exact:true}).click();
 await page.waitForURL('**/projects');
 assert.equal(await page.locator('.jx-moduleSidebar').getByText('Normal conversation',{exact:true}).count(),0,'项目模块不显示对话侧栏');
 await page.getByRole('button',{name:'更多',exact:true}).click();
 for(const name of ['站点','实验室','项目','应用中心']){
  await page.getByRole('menuitem',{name,exact:true}).waitFor();
  assert.equal(await page.getByRole('menuitem',{name,exact:true}).locator('svg').count(),1,name+' 带图标');
 }
 await page.keyboard.press('Escape');
 assert.deepEqual(await page.locator('.jx-moduleSidebar .jx-moduleCategories button').allTextContents(),['项目','站点','应用中心','实验室'],'项目保留四个模块的二级导航');
 await page.reload();
 await page.getByRole('button',{name:'更多',exact:true}).waitFor();
 await page.locator('.jx-moduleSidebar').getByRole('button',{name:'项目',exact:true}).waitFor();
 assert.equal(await page.locator('.jx-moduleSidebar').count(),1,'刷新项目仍显示模块二级侧栏');
 assert.equal(await page.locator('.jx-moduleSidebar').getByText('Normal conversation',{exact:true}).count(),0,'刷新项目仍保持模块侧栏');
 await page.getByRole('button',{name:'能力中心',exact:true}).click();
 for(const [name,slug,entry] of [['插件','plugins','Report plugin'],['技能','skills','Writing skill'],['连接器','connectors','Drive connector'],['智能体','agents','Research agent']]){
  await categories.getByRole('button',{name,exact:true}).click();
  assert.equal(new URL(page.url()).pathname,'/ability-center/'+slug);
  await page.locator('.jx-abilityCenterPane.active').getByText(entry,{exact:true}).first().waitFor();
  assert.equal(await page.locator('.jx-moduleSidebar').getByText(entry,{exact:true}).count(),0,'已安装能力仅在内容区');
 }
 await categories.getByRole('button',{name:'插件',exact:true}).click();
 await page.locator('.jx-abilityCenterPane.active').getByText('Report plugin',{exact:true}).first().waitFor();
 await page.screenshot({path:resolve(output,'desktop.png'),animations:'disabled'});
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'桌面不产生横向溢出');
 await page.getByRole('button',{name:'定时任务',exact:true}).click();

 const taskRow=page.locator('.jx-taskSidebar .jx-historyItem').filter({hasText:'Task execution'});
 await taskRow.waitFor();
 await page.waitForFunction(()=>window.__navigation.loaded('live-task-chat'));
 assert.equal(await taskRow.count(),1,'当前运行归入稳定任务条目');
 assert.equal(await page.locator('.jx-taskSidebar').getByText('Live task conversation',{exact:true}).count(),0,'新运行不替换最早会话显示锚点');
 await taskRow.getByText('Task execution',{exact:true}).click();
 await page.waitForURL('**/automation/task-one/conversations/live-task-chat');
 await page.locator('.jx-taskSidebar').getByRole('button',{name:'全部任务',exact:true}).click();
 liveSessions.push({...liveSession,chat_id:'later-task-chat',title:'Later running conversation',created_at:'2026-09-30T13:00:00Z',updated_at:'2026-09-30T13:00:00Z'});
 await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
 await page.waitForFunction(()=>window.__navigation.loaded('later-task-chat'));
 assert.equal(await taskRow.count(),1,'后续运行仍只有一个稳定任务条目');
 assert.equal(await page.locator('.jx-taskSidebar').getByText('Later running conversation',{exact:true}).count(),0,'后续执行不创建重复条目');
 assert.equal(await page.locator('.jx-taskSidebar').getByText('Daily report',{exact:true}).count(),0,'侧栏展示会话而非任务');
 assert.equal(await page.locator('.jx-taskSidebar h3').count(),0,'侧栏不展示任务状态分组');
 assert.equal(await taskRow.locator('.jx-historyTypeIcon--automation').count(),0,'会话不显示闪电图标');
 await page.mouse.move(1400,900);
 await page.waitForFunction(()=>getComputedStyle(document.querySelector('.jx-taskSidebar .jx-historyItem .jx-historyActions')).opacity==='0');
 await taskRow.hover();
 await taskRow.getByRole('button',{name:'更多操作'}).click();
 await page.getByRole('menuitem').filter({hasText:'删除'}).click();
 await page.locator('.jx-taskSidebar').getByRole('alert').getByRole('button',{name:'取消',exact:true}).click();
 assert.equal(new URL(page.url()).pathname,'/automation','悬浮操作无需先选中会话');
 await taskRow.getByText('Task execution',{exact:true}).click();
 await page.waitForURL('**/automation/task-one/conversations/later-task-chat');
 await page.waitForFunction(()=>document.querySelector('.jx-taskSidebar .jx-historyItem.active'));
 await page.locator('.jx-taskSidebar').getByRole('button',{name:'全部任务',exact:true}).click();
 await page.waitForURL('**/automation');
 assert.equal(await page.locator('.jx-taskSidebar input').count(),0,'移除重复搜索框');
 assert.equal(await page.locator('.jx-taskCreateButton').evaluate(el=>getComputedStyle(el).textAlign),'left','新建入口左对齐');
 await page.locator('.jx-taskSidebar').getByRole('button',{name:'新建定时任务'}).click();
 await page.waitForURL('**/automation/new/conversations/created-setup');
 assert.equal(await page.evaluate(()=>window.__navigation.owner('created-setup')),'new','创建会话持久化任务归属');
 assert.equal(await page.evaluate(()=>window.__navigation.plugin().id),'plugin-one','创建会话引用定时任务插件');
 assert.equal(await page.locator('.jx-taskSidebar').getByRole('button',{name:'新建定时任务',exact:true}).count(),1,'空创建会话不增加重复条目');
 await page.getByRole('button',{name:'搜索对话',exact:true}).click();
 await page.getByPlaceholder('搜索对话').fill('Search task');
 await page.locator('.jx-searchItem').filter({hasText:'Search task execution'}).click();
 await page.waitForURL('**/automation/task-one/conversations/task-chat');
 await page.evaluate(()=>window.__navigation.selectTask());
 await page.getByRole('button',{name:'对话',exact:true}).click();
 assert.equal(new URL(page.url()).pathname,'/c/normal-one','从任务会话回普通对话模块');
 await page.evaluate(()=>window.__navigation.unresolvedTask());
 await page.waitForURL('**/automation/task-one/conversations/unresolved-task-chat');
 await page.getByRole('button',{name:'对话',exact:true}).click();
 await page.waitForURL('**/c/normal-one');
 await page.setViewportSize({width:390,height:844});
 await page.getByRole('button',{name:'Open navigation'}).click();
 await page.getByRole('button',{name:'定时任务',exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('.jx-moduleShell').classList.contains('ant-layout-sider-collapsed'));
 await page.getByRole('button',{name:'Open navigation'}).click();
 await page.locator('.jx-taskSidebar').getByText('Task execution',{exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('.jx-moduleShell').classList.contains('ant-layout-sider-collapsed'));
 assert.equal(new URL(page.url()).pathname,'/automation/task-one/conversations/later-task-chat');
 await page.getByRole('button',{name:'Open navigation'}).click();
 await page.getByRole('button',{name:'我的空间',exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('.jx-moduleShell').classList.contains('ant-layout-sider-collapsed'));
 await page.getByRole('button',{name:'Open navigation'}).click();
 await page.locator('.jx-spaceNavigation').getByText('会话收藏',{exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('.jx-moduleShell').classList.contains('ant-layout-sider-collapsed'));
 assert.equal(new URL(page.url()).pathname,'/my-space/favorites');
 await page.getByRole('button',{name:'Open navigation'}).click();
 await page.waitForFunction(()=>!document.querySelector('.jx-moduleShell').classList.contains('ant-layout-sider-collapsed'));
 await page.waitForFunction(()=>Math.abs(document.querySelector('.jx-moduleSidebar').getBoundingClientRect().x)<1);
 await page.screenshot({path:resolve(output,'mobile.png'),animations:'disabled'});
 assert.ok((await page.locator('.jx-moduleRail').boundingBox()).x>=0,'窄屏抽屉展开后完整显示模块图标栏');
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'窄屏不产生横向溢出');
 await page.reload();
 await page.waitForFunction(()=>document.querySelector('.jx-moduleShell')?.classList.contains('ant-layout-sider-collapsed'));
 await page.setViewportSize({width:1440,height:1000});
 await page.waitForFunction(()=>!document.querySelector('.jx-moduleShell').classList.contains('ant-layout-sider-collapsed'));
 await page.getByRole('button',{name:'定时任务',exact:true}).click();
 const deletingRow=page.locator('.jx-taskSidebar .jx-historyItem').filter({hasText:'Task execution'});
 await page.evaluate(()=>window.__navigation.selectTask());
 await page.waitForURL('**/automation/task-one/conversations/task-chat');
 assert.equal(await deletingRow.evaluate(el=>el.classList.contains('active')),true,'历史执行也激活同一任务条目');
 await deletingRow.hover();
 await deletingRow.getByRole('button',{name:'更多操作'}).click();
 await page.getByRole('menuitem').filter({hasText:'删除'}).click();
 const deletion=page.waitForRequest(request=>request.method()==='DELETE' && request.url().endsWith('/v1/chats/task-chat'));
 await page.locator('.jx-taskSidebar').getByRole('alert').getByRole('button',{name:'删除',exact:true}).click();
 await deletion;
 await page.waitForURL('**/automation');
 await deletingRow.waitFor({state:'detached'});
 assert.equal(await page.evaluate(()=>window.__navigation.owner('task-chat')),undefined,'删除执行会话清理本地状态');
 assert.deepEqual(errors,[],'模块切换没有浏览器运行时错误');
 console.log('module navigation: 四类能力、任务创建与归属、搜索、定时任务未读角标、桌面与窄屏通过');
} catch (error) { console.error('UI:', await page.locator('body').innerText()); throw error; } });
