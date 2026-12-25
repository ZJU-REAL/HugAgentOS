import assert from 'node:assert/strict';
import { withHttpFixturePage } from './lib/browser-harness.mjs';

const fixture = `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { MessageBubble } from './src/components/chat/MessageBubble';
import { useChatStore } from './src/stores/chatStore';
import { processChatStream, markRunCancelledByUser } from './src/hooks/chatStream';
let controller;
import './src/styles/variables.css';
import './src/styles/motion.css';
import './src/styles/chat.css';
import './src/styles/common.css';
import './src/styles/tool.css';
useChatStore.setState({currentChatId:'reveal',store:{order:['reveal'],chats:{reveal:{
 id:'reveal',title:'Reveal',messages:[],createdAt:1,updatedAt:1
}}}});
function Fixture(){
 const messages=useChatStore(s=>s.store.chats.reveal.messages);
 return <main style={{maxWidth:800,padding:24}}>
  <button onClick={async()=>{controller=new AbortController();await processChatStream(await fetch('/api/v1/agents/responses',{method:'POST',signal:controller.signal}),{chatId:'reveal',enableThinking:false,signal:controller.signal});}}>start</button>
  <button onClick={()=>{const run=useChatStore.getState().activeRuns.reveal?.runId;if(run)markRunCancelledByUser(run);controller.abort();}}>cancel</button>
  <button onClick={()=>useChatStore.getState().updateStore(prev=>({...prev,chats:{...prev.chats,reveal:{...prev.chats.reveal,messages:[{uid:'history',role:'assistant',content:'历史正文 **已完成**',isMarkdown:true,isStreaming:false,ts:1}]}}}))}>history</button>
  {messages.map((m,i)=><MessageBubble key={m.uid} m={m} messageIndex={i} currentChatId="reveal" send={()=>{}} exportChatRecord={async()=>{}} />)}
 </main>
}
createRoot(document.getElementById('root')).render(<Fixture/>);
`;
let stream;
await withHttpFixturePage({
  outdir: 'fixture-out', write: false, splitting: true, contents: fixture, apiJson: { code: 20000, data: [] },
  loader: { '.css': 'css', '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl', '.svg': 'dataurl' },
  onRequest: async (req, res, u) => {
    if (u.pathname === '/api/v1/agents/responses') { res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' }); stream = res; res.write(': connected\n\n'); return; }
    if (u.pathname === '/emit') { let body = ''; for await (const chunk of req) body += chunk; stream.write('data: ' + body + '\n\n'); res.end('ok'); return; }
    return false;
  },
}, async ({ page, browser, errors, origin: url }) => { try {
 const emit=(p,data)=>p.request.post(url+'/emit',{data});
 await page.getByRole('button',{name:'start',exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('.jx-msg.assistant'));
 await emit(page,{type:'content',delta:'你好👨‍👩‍👧‍👦é世界'});
 await page.waitForFunction(()=>document.querySelector('.jx-msgText')?.textContent.includes('世界'));
 const animations=await page.locator('.jx-msgText').evaluate(el=>el.getAnimations({subtree:true}).filter(a=>a.animationName==='jxGraphemeReveal').map(a=>({text:a.effect.target.textContent})));
 assert.ok(animations.length>0,'new streamed text must fade in');
 assert.ok(animations.some(a=>a.text==='👨‍👩‍👧‍👦'),'family emoji is one animated grapheme');
 assert.ok(animations.some(a=>a.text==='é'),'combining accent is one animated grapheme');
 await page.waitForFunction(()=>!document.querySelector('.jx-msgText .jx-grapheme'));
 await page.locator('.jx-msgText').evaluate(el=>{
  const node=document.createTreeWalker(el,NodeFilter.SHOW_TEXT).nextNode();
  const range=document.createRange();range.setStart(node,0);range.setEnd(node,2);
  const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
  window.selectedNode=node;
 });
 await emit(page,{type:'content',delta:'\n\n**结论** 新增文字'});
 await page.locator('.jx-msgText strong').waitFor();
 assert.equal(await page.evaluate(()=>getSelection().toString()),'你好','Markdown arrival must preserve selection in earlier text');
 assert.equal(await page.evaluate(()=>window.selectedNode.isConnected),true,'stable prefix text node must survive');
 await page.evaluate(()=>getSelection().removeAllRanges());
 await emit(page,{type:'meta',citations:[{id:'e1',title:'可靠来源',snippet:'证据正文',url:'https://example.com',source_type:'internet'}]});
 await emit(page,{type:'content',delta:' [来源](cite:e1)'});
 await page.locator('.jx-msgText .jx-citeRef').waitFor();
 await emit(page,{type:'content_replace',content:'# 新结论 [来源](cite:e1)'});
 await page.locator('.jx-msgText h1').waitFor();
 assert.equal(await page.locator('.jx-msgText h1 .jx-citeRef').count(),1,'citation portal must move with replaced Markdown structure');
 await page.locator('.jx-msgText h1 .jx-citeRef').hover();
 await page.getByText('可靠来源',{exact:true}).waitFor();
 await emit(page,{type:'content_replace',content:'<img src="/bad-image" onerror="window.injected=true">\n\n[unsafe](javascript:alert(1))\n\n[external](https://example.com)'});
 await page.locator('.jx-msgText img').waitFor({state:'attached'});
 assert.equal(await page.locator('.jx-msgText img').getAttribute('onerror'),null,'model HTML must not retain executable event attributes');
 assert.equal(await page.locator('.jx-msgText').getByText('unsafe',{exact:true}).getAttribute('href'),null,'model Markdown must not retain javascript links');
 const external=page.locator('.jx-msgText').getByRole('link',{name:'external',exact:true});
 assert.equal(await external.getAttribute('target'),'_blank','external links retain their new-tab behavior');
 assert.equal(await external.getAttribute('rel'),'noopener noreferrer');

 await emit(page,{type:'content_replace',content:'批量输出'.repeat(125)});
 await page.waitForFunction(()=>document.querySelector('.jx-msgText')?.textContent.trim().length===500);
 const burst=await page.locator('.jx-msgText').evaluate(el=>el.getAnimations({subtree:true}).filter(a=>a.animationName==='jxGraphemeReveal').map(a=>a.effect.getTiming().delay));
 assert.ok(burst.length>0);
 assert.ok(Math.max(...burst)<=601,'large burst must not leave an unbounded display backlog');
 await emit(page,'[DONE]');
 await page.locator('.jx-bubble.streaming').waitFor({state:'hidden'});
 assert.equal(await page.locator('.jx-msgText').evaluate(el=>el.getAnimations({subtree:true}).filter(a=>a.animationName==='jxGraphemeReveal').length),0,'completion flushes all pending characters');
 await page.locator('.jx-msgText').scrollIntoViewIfNeeded();
 assert.equal(await page.locator('.jx-msgText').innerText(),'批量输出'.repeat(125));
 assert.ok(await page.locator('.jx-msgText').evaluate(el=>{const w=document.createTreeWalker(el,NodeFilter.SHOW_TEXT);let n=0;while(w.nextNode())n++;return n<10;}),'finished text must not retain hundreds of grapheme nodes');
 await page.getByRole('button',{name:'history',exact:true}).click();
 await page.getByText('已完成',{exact:true}).waitFor();
 assert.equal(await page.locator('.jx-msgText').evaluate(el=>el.getAnimations({subtree:true}).filter(a=>a.animationName==='jxGraphemeReveal').length),0,'history is shown immediately');
 await page.close();

 const start=async(reducedMotion='no-preference')=>{
  const p=await browser.newPage({reducedMotion});
  p.on('pageerror',e=>errors.push(e.message));
  await p.goto(url);await p.getByRole('button',{name:'start',exact:true}).click();
  await p.waitForFunction(()=>document.querySelector('.jx-msg.assistant'));
  return p;
 };

 const split=await start();
 await emit(split,{type:'content',delta:'组合e'});
 await split.waitForFunction(()=>document.querySelector('.jx-msgText')?.textContent.includes('组合e'));
 await emit(split,{type:'content',delta:'́👩'});
 await split.waitForFunction(()=>document.querySelector('.jx-msgText')?.textContent.includes('é👩'));
 await emit(split,{type:'content',delta:'‍💻结束'});
 await split.waitForFunction(()=>document.querySelector('.jx-msgText')?.textContent.includes('👩‍💻结束'));
 assert.equal(await split.locator('.jx-msgText').innerText(),'组合é👩‍💻结束');
 assert.equal(await split.locator('.jx-msgText').evaluate(el=>[...el.querySelectorAll('.jx-grapheme')].some(n=>n.textContent==='́'||n.textContent==='‍'||n.textContent==='💻')),false,'cross-frame clusters do not animate as detached combining/ZWJ suffixes');
 await emit(split,'[DONE]');await split.close();

 const diagram=await start();
 await emit(diagram,{type:'content',delta:'\x60\x60\x60mermaid\ngraph LR; A-->B\n\x60\x60\x60'});
 await diagram.locator('.jx-mermaid').waitFor();
 assert.equal(await diagram.locator('.jx-mermaid svg.flowchart').count(),0,'charts wait until stream completion');
 await emit(diagram,'[DONE]');
 await diagram.locator('.jx-mermaid svg.flowchart').waitFor({timeout:30000});
 assert.equal(await diagram.locator('.jx-mermaid .jx-grapheme').count(),0);
 await diagram.close();

 // A network chunk can end inside a citation marker that opens a list item.
 // The half-written marker must never be shown as text, and the finished
 // marker must not inherit the text container that sat at the same position.
 const leading=await start();
 await emit(leading,{type:'meta',citations:[{id:'e1',title:'镇海通知',snippet:'证据正文',url:'https://example.com',source_type:'internet'}]});
 const settled=async marker=>{
  await leading.waitForFunction(marker=>document.querySelector('.jx-msgText')?.textContent.includes(marker),marker);
  await leading.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  return leading.locator('.jx-msgText').evaluate(el=>el.textContent);
 };
 await emit(leading,{type:'content',delta:'调整内容\n\n- [镇海区'});
 assert.ok(!(await settled('调整内容')).includes('[镇海区'),'an unclosed bracket at the stream tail is withheld');
 await emit(leading,{type:'content',delta:'多所初中]('});
 await emit(leading,{type:'content',delta:'\n\n第二段'});
 const unclosed=await settled('第二段');
 assert.ok(unclosed.includes('[镇海区多所初中]('),'a bracket that never closes is released once the line ends');
 await emit(leading,{type:'content_replace',content:'调整内容\n\n- [镇海区'});
 await settled('调整内容');
 await emit(leading,{type:'content',delta:'多所初中]('});
 await leading.waitForTimeout(150);
 await emit(leading,{type:'content',delta:'cite:e1)向家长发出通知'});
 await settled('向家长发出通知');
 await leading.locator('.jx-msgText li .jx-citeRef').waitFor();
 const item=await leading.locator('.jx-msgText li').evaluate(li=>({
  text:li.textContent,
  strayText:[...li.querySelectorAll('[data-jxcit]')].map(el=>[...el.childNodes].filter(n=>n.nodeType===3).map(n=>n.textContent).join('')).join(''),
 }));
 assert.ok(!item.text.includes('['),'no half-written marker text remains in the list item: '+item.text);
 assert.equal(item.strayText,'','citation placeholder holds only the citation chip');
 await emit(leading,'[DONE]');
 await leading.locator('.jx-bubble.streaming').waitFor({state:'hidden'});
 await leading.close();

 const restored=await start();
 await restored.request.post(url+'/emit',{data:{type:'run_snapshot',event_offset:10,state:{
  run_id:'restore-run',message_id:'restore-message',started_at:1,event_offset:10,terminal:false,signals:{},
  tools:[],blocks:[{kind:'text',content:'恢复的旧文字'}]
 }}});
 await restored.getByText('恢复的旧文字',{exact:true}).waitFor();
 assert.equal(await restored.locator('.jx-msgText').evaluate(el=>el.getAnimations({subtree:true}).filter(a=>a.animationName==='jxGraphemeReveal').length),0,'snapshot must not replay existing text');
 await emit(restored,{type:'content',delta:'继续生成👩‍💻',event_offset:11});
 await restored.waitForFunction(()=>document.querySelector('.jx-msgText')?.textContent.includes('继续生成'));
 assert.ok(await restored.locator('.jx-msgText').evaluate(el=>el.getAnimations({subtree:true}).some(a=>a.effect.target.textContent==='👩‍💻')),'new content after snapshot animates');
 await restored.getByRole('button',{name:'cancel',exact:true}).click();
 await restored.locator('.jx-bubble.streaming').waitFor({state:'hidden'});
 assert.equal(await restored.locator('.jx-msgText').evaluate(el=>el.getAnimations({subtree:true}).filter(a=>a.animationName==='jxGraphemeReveal').length),0,'cancel reveals all received text');
 await restored.waitForFunction(()=>document.querySelector('.jx-msgText')?.innerText==='恢复的旧文字继续生成👩‍💻');
 assert.equal(await restored.locator('.jx-msgText').innerText(),'恢复的旧文字继续生成👩‍💻');
 await restored.close();

 assert.deepEqual(errors,[]);
 console.log('PASS real SSE → reducer → message bubble: graphemes and reference animation parameters');
} finally { stream?.end(); } });
