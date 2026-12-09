(function(){
var bar=document.getElementById('hugagent-mac-titlebar');if(!bar)return;
document.documentElement.dataset.desktopPlatform='macos';
if(new URLSearchParams(location.search).get('quickask')==='1'){
  bar.remove();var style=document.getElementById('hugagent-titlebar-style');if(style)style.remove();
}
})();
