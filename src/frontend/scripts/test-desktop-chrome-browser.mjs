import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
// The Electron shell's own chrome blocks (desktop/src/main/proxy/chrome.ts) and its real proxy,
// started with the proxy unit tests' fake dependencies.
import { injectAfterBody, loadChromeAssets, platformTitlebarBlock } from '../../../desktop/src/main/proxy/chrome.ts';
import { SHARED_DIR, startHarness } from '../../../desktop/test/unit/proxy/helpers.ts';
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const output = resolve('node_modules/.tmp/desktop-chrome');
await mkdir(output, { recursive: true });
const chromeAssets = loadChromeAssets(SHARED_DIR);
/** The shell's SPA chrome for a platform, injected right after <body> exactly as the proxy does. */
const withChrome = (html, variant) => injectAfterBody(html, platformTitlebarBlock(chromeAssets, variant, true, false));
/** Linux (UOS) gets the Windows chrome; run it through the real proxy in local + cloud mode. */
async function proxyHarness(indexHtml) {
  const webDir = await mkdtemp(join(tmpdir(), 'desktop-chrome-web-'));
  await writeFile(join(webDir, 'index.html'), indexHtml);
  const paths = Object.fromEntries(['configDir','localDataDir','cacheDir','localServerRoot','localServerDataDir','capsRoot','resourceDir','webDir','homeDir','electronUserData'].map(key => [key, webDir]));
  const harness = await startHarness({ paths: { ...paths, sharedDir: SHARED_DIR }, provisionMode: 'dual', initModePrefill: 'dual', hybridLocal: true, platformName: 'linux', chromeVariant: 'windows' });
  return { proxy: harness.proxy, async close() { await harness.proxy.close(); await rm(webDir, { recursive: true, force: true }); await rm(harness.webDir, { recursive: true, force: true }); } };
}
await build({stdin:{contents:`
import { createRoot } from 'react-dom/client';
import { Layout } from 'antd';
import { createBrowserRouter,RouterProvider } from 'react-router';
import { AppThemeProvider } from './src/AppThemeProvider';
import { Sidebar } from './src/components/sidebar/Sidebar';
import { AppLoadingSkeleton } from './src/components/common/AppLoadingSkeleton';
import { bindRouter } from './src/routing/navigation';
import { useUIStore,useAuthStore,useCatalogStore,useChatStore,useEditionStore } from './src/stores';
import './src/styles/index';
useAuthStore.setState({authUser:{user_id:'fixture',username:'tester'},authChecking:false});
useEditionStore.setState({loaded:true,edition:'ee',features:{}});
useCatalogStore.setState({catalog:{skills:[],mcp:[],agents:[],kb:[]},catalogLoading:false});
useChatStore.setState({currentUserId:'fixture',chatsLoading:false});
const actions={onNewChat:()=>{document.documentElement.dataset.chatClicked='yes'},onNewProjectChat:()=>{},onDeleteChat:()=>{},onTogglePinned:()=>{},onToggleFavorite:()=>{},onStartRename:()=>{},onCommitRename:()=>{},onExportChat:()=>{},onSelectChat:()=>{},onSetPanel:(p,s)=>useCatalogStore.getState().setPanel(p,s)};
function Workspace(){return <Layout className="jx-appShell" style={{height:'100vh'}}><Sidebar {...actions}/><Layout className="jx-appMainLayout"><div className="jx-primaryPane is-chatSurface"><header className="jx-chatTopbar">桌面工作区</header><div style={{flex:1,padding:32}}>聊天与工作内容</div></div></Layout></Layout>}
const router=createBrowserRouter([{path:'*',element:<Workspace/>}]);bindRouter(router);
const root=createRoot(document.getElementById('root'));
window.__fixture={theme:mode=>useUIStore.getState().setThemeMode(mode),collapse:v=>useUIStore.getState().setSiderCollapsed(v),loading:()=>root.render(<AppThemeProvider><AppLoadingSkeleton/></AppThemeProvider>)};
root.render(<AppThemeProvider><RouterProvider router={router}/></AppThemeProvider>);
`,resolveDir:process.cwd(),loader:'tsx'},outdir:output,entryNames:'fixture',splitting:true,bundle:true,jsx:'automatic',format:'esm',define:{'import.meta.env':'{"VITE_DEFAULT_LANGUAGE":"zh-CN"}'},loader:{'.css':'css','.svg':'dataurl','.woff2':'dataurl','.woff':'dataurl','.ttf':'dataurl'}});
const kits=[];
const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM});
try{
 for(const platform of ['windows','macos','linux']){
  // Shell row: Windows/Linux menus 32px; on macOS none once the app draws its title row (28px drag strip otherwise).
  // Linux is served by the real proxy in local + cloud mode, which adds the location filter.
  const mac=platform==='macos',proxied=platform==='linux',height=mac?0:32,legacy=mac?28:height,row=40;
  const page=await browser.newPage({viewport:{width:1440,height:900},locale:'zh-CN'});
  await page.addInitScript(() => localStorage.setItem('jx_lang', 'zh-CN'));
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const bare='<html><head><meta charset="utf-8"><link rel="stylesheet" href="/fixture.css"></head><body><div id="root"></div><script type="module" src="/fixture.js"></script></body></html>';
  const index=proxied?bare:withChrome(bare,mac?'mac':'windows');
  const kit=proxied?await proxyHarness(bare):null;
  if(kit)kits.push(kit);
  const documentHtml=kit?await (await fetch(kit.proxy.origin+'/')).text():index;
  await page.route('http://desktop.test/**',async route=>{
   const path=new URL(route.request().url()).pathname;
   if(/^\/[\w-]+\.(js|css)$/.test(path))return route.fulfill({contentType:path.endsWith('.css')?'text/css':'text/javascript',body:await readFile(resolve(output,path.slice(1)))});
   if(path.startsWith('/api/'))return route.fulfill({json:{code:10000,data:[]}});
   if(path.startsWith('/home/')){
    const body=await readFile(resolve('public',path.slice(1))).catch(()=>null);
    return body?route.fulfill({contentType:path.endsWith('.svg')?'image/svg+xml':'image/png',body}):route.fulfill({status:404});
   }
   return route.fulfill({contentType:'text/html',body:documentHtml});
  });
  await page.goto('http://desktop.test/');
  await page.locator('.jx-moduleRail').waitFor();
  for(const theme of ['light','dark']){
   await page.evaluate(mode=>window.__fixture.theme(mode),theme);
   await page.waitForFunction(mode=>(document.documentElement.dataset.theme||'light')===mode,theme);
   for(const collapsed of [false,true]){
    await page.evaluate(v=>window.__fixture.collapse(v),collapsed);
    await page.waitForTimeout(250);
    const surfaces=await page.evaluate(mac=>{
     const get=selector=>{const el=document.querySelector(selector);if(!el)return null;const s=getComputedStyle(el),r=el.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,bottom:r.bottom,color:s.backgroundColor,image:s.backgroundImage,size:s.backgroundSize,attachment:s.backgroundAttachment};};
     const buttons=[...document.querySelectorAll('.jx-desktopTitlebar button')].map(b=>b.getBoundingClientRect());
     const header=document.querySelector('.jx-chatTopbar'),headerStart=header?header.getBoundingClientRect().x+parseFloat(getComputedStyle(header).paddingLeft):0;
     return {bar:get(mac?'#hugagent-mac-titlebar':'#hugagent-titlebar'),rail:get('.jx-moduleRail'),sidebar:get('.jx-moduleSidebar'),main:get('.jx-appMainLayout'),pane:get('.jx-primaryPane'),titlebar:get('.jx-desktopTitlebar'),buttons:buttons.map(r=>({x:r.x,y:r.y,width:r.width})),headerStart,scroll:document.documentElement.scrollWidth,viewport:innerWidth};
    },mac);
    assert.equal(surfaces.rail.y,height+row,platform+' navigation starts below the title row');
    assert.equal(surfaces.main.y,height,platform+' content clears window controls');
    {
     assert.equal(surfaces.titlebar.y,height,platform+' title row sits under the shell row');
     // The proxied Linux page boots in local + cloud mode, which adds the location filter before search.
     assert.deepEqual(surfaces.buttons.map(b=>b.x),mac?[88,126,156,186]:proxied?[46,84,114,144,174]:[46,84,114,144],platform+' sidebar, back, forward, (filter) and search keep their place');
     assert.ok(surfaces.buttons.every(b=>b.width===28&&b.y===height+6),'title row buttons are 28px and centred');
     assert.equal(surfaces.headerStart,collapsed?(mac?238:proxied?226:196):316,'title aligns with the content card, or follows the buttons when collapsed');
     assert.equal(await page.locator('.jx-moduleSidebarHeader').count(),0,'conversation sidebar drops its brand and search row');
    }
    for(const key of ['color','image','size','attachment'])assert.equal(surfaces.bar[key],surfaces.rail[key],'chrome and rail share '+key);
    assert.equal(surfaces.rail.width,52,'compact navigation rail');
    assert.equal(surfaces.main.x,collapsed?52:300,'content follows the compact rail and secondary sidebar');
    const button=await page.locator('.jx-moduleButton').first().boundingBox();
    assert.equal(button.width,36,'navigation retains its click target');
    assert.ok(button.x>=surfaces.rail.x && button.x+button.width<=surfaces.rail.x+surfaces.rail.width,'navigation button fits inside rail');
    assert.ok(surfaces.scroll<=surfaces.viewport,'no horizontal overflow');
    await page.screenshot({path:resolve(output,platform+'-'+theme+'-'+(collapsed?'collapsed':'expanded')+'.png'),animations:'disabled'});
   }
  }
  await page.evaluate(()=>{window.__fixture.collapse(false);window.__fixture.theme('light');});
  {
   const filter=page.locator('.jx-desktopTitlebar button[aria-haspopup="menu"]');
   assert.equal(await filter.count(),proxied?1:0,'the chat location filter shows only in local + cloud mode');
   if(proxied){
    await filter.click();
    await page.getByRole('menuitem',{name:'本机对话'}).waitFor();
    await page.screenshot({path:resolve(output,platform+'-location-filter.png'),animations:'disabled'});
    await page.getByRole('menuitem',{name:'本机对话'}).click();
    assert.equal(await filter.getAttribute('aria-pressed'),'true','a narrowed filter shows the pressed state');
    await filter.click();
    await page.getByRole('menuitem',{name:'全部对话'}).click();
    assert.equal(await filter.getAttribute('aria-pressed'),'false','all chats clears the pressed state');
   }
  }
  await page.locator('.jx-newChatBtn').click();
  assert.equal(await page.locator('html').getAttribute('data-chat-clicked'),'yes');
  if(!mac){await page.getByRole('button',{name:'文件',exact:true}).click();await page.locator('#hugagent-file-menu').waitFor({state:'visible'});await page.keyboard.press('Escape');await page.locator('#hugagent-file-menu').waitFor({state:'hidden'});}
  await page.setViewportSize({width:760,height:800});
  await page.evaluate(()=>window.__fixture.collapse(false));await page.waitForTimeout(250);
  assert.equal(await page.locator('.jx-desktopTitlebar').count(),0,'phone layout keeps its own header');
  assert.equal((await page.locator('.jx-moduleSidebar').boundingBox()).y,legacy,'narrow navigation clears chrome');
  await page.evaluate(()=>window.__fixture.collapse(true));await page.waitForTimeout(250);
  assert.equal(await page.locator('.jx-moduleRail').evaluate(el=>el.getBoundingClientRect().right<=0),true,'narrow collapsed navigation is offscreen');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:resolve(output,platform+'-narrow.png'),animations:'disabled'});
  await page.setViewportSize({width:1440,height:900});
  await page.evaluate(()=>window.__fixture.loading());await page.locator('.jx-appLoading').waitFor();
  assert.equal(await page.locator('.jx-appLoading').evaluate(el=>getComputedStyle(el).paddingTop),legacy+'px','loading keeps safe area');
  assert.equal(await page.locator('.jx-appLoading-sidebar').evaluate(el=>el.getBoundingClientRect().width),300,'loading reserves the same navigation width');
  await page.screenshot({path:resolve(output,platform+'-loading.png'),animations:'disabled'});
  assert.deepEqual(errors,[]);await page.close();
 }
 console.log('Desktop chrome: shared colors/gradient, themes, collapse, safe areas, menus, narrow layout and loading passed');
}finally{await browser.close();for(const kit of kits)await kit.close();}
