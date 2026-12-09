(function(){
if(new URLSearchParams(location.search).get('quickask')==='1')return;
// 标题栏那一行拖动窗口、双击最大化：壳自己的条，以及 SPA 顶部那行（侧栏开关一行、对话标题行、
// 模块顶条、侧栏让出的顶边）里没有控件的空白处。
var SIDER_TOP='.jx-sider>.ant-layout-sider-children,.jx-classicModuleShell>.ant-layout-sider-children';
var SURFACE='#hugagent-titlebar,#hugagent-mac-titlebar,.jx-desktopTitlebar,.jx-chatTopbar,.jx-frameTop,.jx-moduleSidebarHeader,'+SIDER_TOP;
var CONTROL='button,a,input,textarea,select,label,[role=button],[role=tab],[role=menuitem],[contenteditable],.tb-drop,.ant-segmented,.ant-select';
function isDragSurface(event){
  var target=event.target;
  if(event.button!==0||!(target instanceof Element)||target.closest(CONTROL))return false;
  var surface=target.closest(SURFACE);
  // 侧栏只有标题栏下面让出的那条顶边可拖，里面的列表不行。
  return !!surface&&(surface===target||!surface.matches(SIDER_TOP));
}
function drag(){window.location.href='/__desktop/win?action=drag';}
// 拖动哨兵是一次「发起即取消」的导航。WebView2 会先跑页面的 beforeunload（未保存的编辑会弹确认）、还会把缩放复位，
// 所以 Windows/Linux 按住移动超过几像素才发，点一下标题、标签之类的非按钮元素照常是点击。
// macOS 的 WKWebView 没有这两个问题，而 AppKit 的窗口拖动要从按下那一刻开始，按下即发。
var mac=document.documentElement.dataset.desktopPlatform==='macos',pressed=null;
document.addEventListener('mousedown',function(event){
  if(!isDragSurface(event)){pressed=null;return;}
  if(mac)drag();else pressed={x:event.screenX,y:event.screenY};
});
document.addEventListener('mousemove',function(event){
  if(!pressed)return;
  if(!(event.buttons&1)){pressed=null;return;}
  if(Math.abs(event.screenX-pressed.x)+Math.abs(event.screenY-pressed.y)<4)return;
  pressed=null;drag();
},{passive:true});
document.addEventListener('mouseup',function(){pressed=null;});
document.addEventListener('dblclick',function(event){if(isDragSurface(event))window.location.href='/__desktop/win?action=toggle-maximize';});
})();
