// Real HTTP routes + real cross-origin sites. No production lifespan or data.
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { buildFixture, withHttpServer, withPage } from './lib/browser-harness.mjs';
import { startUvicornFixture } from './lib/workbench-http-harness.mjs';
import { workbenchTestPython } from './workbench-test-python.mjs';

const root = resolve('../..');
const scratch = resolve(root, '.scratch/workbench-14/browser-' + Date.now()), output = resolve(scratch, 'static');
const host = 'http://127.0.0.1:5254', external = 'http://localhost:5255';
await buildFixture({ output, loader: { '.css': 'empty' }, writeHtml: { css: false }, contents: `
import {createRoot} from 'react-dom/client';
import {useState} from 'react';
import {EmbeddedExternalApplication} from './src/workbench/EmbeddedExternalApplication';
import {useApplicationDirectory, reloadDirectory} from './src/workbench/catalog';
import {useAuthStore} from './src/stores/authStore';
useAuthStore.setState({authUser:{user_id:'fixture',sso_token:'must-never-leak'}});
function Fixture(){
 const catalog=useApplicationDirectory(), [key,setKey]=useState('');
 return <><button onClick={reloadDirectory}>Reload catalog</button>
 {catalog.items.filter(i=>i.declaration.target.mode==='embedded').map(i=>
 <button key={i.applicationKey} onClick={()=>setKey(i.applicationKey)}>{i.applicationKey}</button>)}
 <button onClick={()=>setKey('')}>Close embed</button>
 {key && <EmbeddedExternalApplication key={key} applicationKey={key}/>}</>;
}
createRoot(document.getElementById('root')).render(<Fixture/>);
` });
await writeFile(resolve(output, 'unprotected'), '<html><body><div id="root"></div><script type="module" src="/fixture.js"></script></body></html>');
const destinations=[];
const siteHandler=(req,res)=>{
  destinations.push(req.url);
  if(req.url==='/redirect-host'){res.writeHead(302,{Location:host});res.end();return;}
  if(req.url==='/report.csv'){
    res.writeHead(200,{'Content-Type':'text/csv','Content-Disposition':'attachment; filename="report.csv"'});
    res.end('a,b\n1,2\n');return;
  }
  const policy=req.url==='/xfo' ? {'X-Frame-Options':'DENY'} :
    req.url==='/csp' ? {'Content-Security-Policy':"frame-ancestors 'none'"} : {};
  if(req.url.startsWith('/forged')){
    res.writeHead(200,{'Content-Type':'text/html'});
    res.end('<script>parent.parent.postMessage({type:"hugagent.external.ready",protocolVersion:"1.0.0",nonce:decodeURIComponent(location.hash.slice(1))},'+JSON.stringify(host)+');</script>');
    return;
  }
  const wrong=req.url==='/wrong';
  const wrongOrigin=req.url==='/wrong-origin';
  const quiet=req.url==='/quiet';
  res.writeHead(200,{'Content-Type':'text/html',...policy});
  res.end(`<!doctype html><h1>External test page</h1>
<a id="attachment" href="/report.csv">attachment</a><a id="blob" download="blob.txt">blob</a>
<a id="blank" href="/report.csv" target="_blank">blank</a><a id="cross" href="http://localhost:5256/report.csv">cross</a><script>
document.getElementById('blob').href=URL.createObjectURL(new Blob(['blob']));
try{localStorage.setItem('external','only-external')}catch{}
let denied=false; try{top.localStorage.getItem('host-secret')}catch{denied=true}
window.hostDenied=denied;
window.popup=window.open('about:blank','_blank');
window.addEventListener('message',event=>{
 if(event.source!==parent || event.origin!==${JSON.stringify(host)} || event.data?.type!=='hugagent.external.init')return;
 if(${quiet})return;
 if(${wrongOrigin}){const f=document.createElement('iframe');f.src='http://localhost:5256/forged#'+encodeURIComponent(event.data.nonce);document.body.append(f);return;}
 parent.postMessage({type:'hugagent.external.ready',protocolVersion:'1.0.0',
  nonce:${wrong}?'wrong-nonce':event.data.nonce},event.origin);
});
</script>`);
};
let log = '';
await withHttpServer(siteHandler, { port: 5256 }, () => withHttpServer(siteHandler, { port: 5255 }, async () => {
  const server = await startUvicornFixture({
    python: workbenchTestPython(root), app: 'tests.features.workbench.workbench_embed_http_fixture:app', port: 5254, attempts: 200, onLog: (c) => { log += c; },
    env: { ...process.env, PYTHONPATH: 'src/backend', AUTH_MODE: 'remote', CONFIG_TOKEN: 'wb14-test-config', DATABASE_URL: 'sqlite:///' + resolve(scratch, 'http.db'), STORAGE_PATH: resolve(scratch, 'storage'), TMPDIR: scratch, WB14_BROWSER_OUTPUT: output },
  });
  try {
    await withPage({ contextOptions: {} }, async ({ page, context, errors }) => {
 const headers={'Authorization':'Bearer wb14-test-config','Content-Type':'application/json'};
 for(const [id,path,ready,originStorage] of [
  ['ready','/ready','integrated',true],['quiet','/quiet','unconfirmed',false],
  ['wrong','/wrong','integrated',true],['wrong_origin','/wrong-origin','integrated',true],['xfo','/xfo','integrated',true],
  ['csp','/csp','integrated',true],['redirect','/redirect-host','integrated',true],
 ]){
  const response=await fetch(host+'/api/v1/workbench/admin/external-applications',{
   method:'POST',headers,body:JSON.stringify({enabled:true,
    declaration:{schemaVersion:'1.0.0',id,title:id,target:{kind:'external',mode:'embedded',url:external+path}},
    embedding:{origin:external,ready,originStorage,allowForms:false}})});
  assert.equal(response.status,200,await response.text());
 }
 await page.goto(host);
 await page.evaluate(()=>localStorage.setItem('host-secret','must-never-leak'));
 // Embedding policy must round-trip through the administrator API.
 const saved=(await(await fetch(host+'/api/v1/workbench/admin/external-applications',{headers})).json()).data.items.find(item=>item.declaration.id==='ready');
 assert.deepEqual(saved.embedding,{origin:external,ready:'integrated',originStorage:true,allowForms:false});
 assert.equal((await fetch(host+'/api/v1/workbench/admin/external-applications/'+encodeURIComponent(saved.applicationKey),{method:'PUT',headers,
  body:JSON.stringify({declaration:saved.declaration,enabled:true,embedding:saved.embedding,revision:saved.revision})})).status,200);
 // Discovery must not create external frames or fetch sites.
 await page.getByRole('button',{name:'external:ready',exact:true}).waitFor();
 assert.equal(destinations.length,0);
 await page.getByRole('button',{name:'external:ready',exact:true}).click();
 await page.getByText('外部页面已确认就绪',{exact:true}).waitFor();
 const carrier=page.locator('iframe').first();
 assert.equal(await carrier.getAttribute('referrerpolicy'),'no-referrer');
 assert.ok((await carrier.getAttribute('allow')).includes("clipboard-read 'none'"));
 const remote=page.frames().find(f=>f.url()===external+'/ready');
 assert.ok(remote);
 assert.equal(await remote.evaluate(()=>window.hostDenied),true);
 assert.equal(await remote.evaluate(()=>window.popup===null),true);
 assert.equal(await remote.evaluate(()=>document.referrer),'');
 assert.equal(context.pages().length,1);
 // Downloads need the sandbox grant on both frames. New windows and other origins stay blocked.
 for(const [id,name] of [['attachment','report.csv'],['blob','blob.txt'],['blank',null],['cross',null]]){
  const download=page.waitForEvent('download',{timeout:name?10000:1500}).then(d=>d.suggestedFilename(),()=>null);
  await remote.locator('#'+id).click();
  assert.equal(await download,name,id);
 }
 // Wrong source cannot claim ready. No plugin/native bridge is installed.
 await page.evaluate(()=>window.postMessage({type:'hugagent.external.ready',nonce:'spoof'},'*'));
 await page.getByRole('button',{name:'Close embed',exact:true}).click();
 assert.equal(await page.locator('iframe').count(),0);
 for(const id of ['quiet','wrong','wrong_origin','xfo','csp','redirect']){
  await page.getByRole('button',{name:'external:'+id,exact:true}).click();
  await page.getByText('未确认就绪。页面可能仍在加载，或不允许嵌入。',{exact:true}).waitFor({timeout:12000});
  assert.equal(await page.getByText('外部页面已确认就绪',{exact:true}).count(),0);
  await page.getByRole('button',{name:'Close embed',exact:true}).click();
 }
 await page.getByRole('button',{name:'external:ready',exact:true}).click();
 await page.getByText('外部页面已确认就绪',{exact:true}).waitFor();
 const popupPromise=page.waitForEvent('popup');
 await page.getByRole('button',{name:'在浏览器中打开',exact:true}).click();
 const popup=await popupPromise;
 await popup.waitForURL(external+'/ready');
 assert.equal(await popup.evaluate(()=>window.opener),null);
 assert.equal(await popup.evaluate(()=>document.referrer),'');
 assert.ok(!popup.url().includes('token'));
 await popup.close();
 await page.evaluate(()=>{window.open=()=>null;});
 await page.getByRole('button',{name:'在浏览器中打开',exact:true}).click();
 await page.getByText('浏览器已阻止弹窗，请允许弹窗后重试',{exact:true}).waitFor();
 // Integrated mode must fail closed if the deployment omits host ancestor isolation.
 await page.goto(host+'/unprotected');
 await page.getByRole('button',{name:'external:ready',exact:true}).click();
 await page.getByText('宿主未启用安全嵌入隔离，请在浏览器中打开',{exact:true}).waitFor();
 assert.equal(await page.locator('iframe').count(),0);
 assert.ok(destinations.every(url=>!url.includes('must-never-leak')));
 assert.deepEqual(errors,[]);
 console.log('Embedded application: lazy load, readiness, downloads, storage and popup isolation, wrong source/origin/nonce, XFO, CSP and redirect blocked');
    });
  } finally { await server.stop(); await writeFile(resolve(scratch, 'http.log'), log); }
}));
