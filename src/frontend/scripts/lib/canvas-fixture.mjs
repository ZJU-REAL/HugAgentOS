import { withFixturePage } from './browser-harness.mjs';

export function withCanvasLayoutFixture({ name, viewport, timeout, style, onRoute, svgBody, exposeStore = false }, fn) {
  return withFixturePage({
    name, origin: 'https://layout.test', viewport, timeout, useFixturePlugin: true, style, onRoute, svgBody,
    contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { InputArea } from './src/components/chat/InputArea';
import { RightSidebarPanel } from './src/components/canvas/RightSidebarPanel';
import { useCanvasStore } from './src/stores/canvasStore';
import { useModelCapabilitiesStore } from './src/stores/modelCapabilitiesStore';
import './src/styles/variables.css';
import './src/styles/common.css';
import './src/styles/chat.css';
import './src/styles/tool.css';
import './src/styles/myspace.css';
import './src/styles/canvas.css';
import './src/styles/mobile.css';
useModelCapabilitiesStore.setState(s => ({capabilities:{...s.capabilities,user_model_switch_enabled:true,user_selectable_models:[{provider_id:'long',display_name:'DeepSeek-V4.1-Flash-Long-Model-Name',is_default:true}]}}));
${exposeStore ? 'window.canvasStore=useCanvasStore;' : ''}
const file={file_id:'report', name:'项目知识体系与人工智能技术标准体系_导读.txt',url:'/files/report',mime_type:'text/plain'};
function Fixture(){
 const open=useCanvasStore(s=>s.isOpen), full=useCanvasStore(s=>s.isFullscreen), width=useCanvasStore(s=>s.panelWidth);
 const inputRef=React.useRef(null), fileRef=React.useRef(null);
 return <><nav><button onClick={()=>useCanvasStore.getState().openCanvas(file)}>Preview</button><button onClick={()=>useCanvasStore.getState().closeCanvas()}>Close</button><button onClick={()=>document.documentElement.dataset.theme='dark'}>Dark</button></nav>
 <div className="shell"><aside className="navigation"><h2>项目</h2><p>产业链构建</p></aside>
 <main className={'jx-appMainLayout'+(full?' is-canvasFullscreen':'')} style={{display:'flex',height:'100%',overflow:'hidden','--jx-canvas-preferred-width':width ? width+'px' : undefined}}>
 <div className={'jx-primaryPane is-chatSurface'+(open?' is-canvasOpen':'')}>
 <header className="jx-chatTopbar"><span className="jx-chatTopbarTitle">产业链构建 / 总结文件夹</span></header>
 <div className="jx-mainRow"><div className="jx-content"><div className="jx-panel"><div className="jx-chatWrap">
 <div className="jx-msg assistant"><div className="jx-bubble jx-md"><p>已把文件发给你了，请查收对话区的附件。</p><p>项目原文件：<code>项目资料集/项目知识体系与人工智能技术标准体系_导读.pptx</code></p><p><a href="#">https://example.com/very-long-unbroken-project-file-name-with-more-than-one-hundred-characters-for-layout-checking.pptx</a></p><pre><code>const longLine = 'code keeps its own horizontal scroll';</code></pre></div></div>
 <div className="jx-chatFooter"><InputArea inputRef={inputRef} fileInputRef={fileRef} send={()=>{document.documentElement.dataset.sent='true'}} handleFileSelect={()=>{}} removeFile={()=>{}} /></div>
 </div></div></div></div></div>
 {open&&<div className={'jx-canvasPanelSlot'+(full?' is-fullscreen':'')} style={{display:'flex',flex:'none',height:'100%',minWidth:0}}><RightSidebarPanel/></div>}
 </main></div></>;
}
createRoot(document.getElementById('root')).render(<Fixture/>);
`,
  }, fn);
}
