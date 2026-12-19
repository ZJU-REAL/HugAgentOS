import { randomUUID } from './uuid';
import { saveBlob } from '../utils/download';
import { assertActive, safeFileName, safePlatformUrl, type RuntimeCapabilities } from './platformAdapter';
import { PLATFORM_FILE_LIMIT } from '../constants/workbench';
import { encodeBlob, type PlatformBootstrap, type PlatformFile } from './platformAdapter';
import {projectRuntimeCapabilities,type PlatformAdapter} from './platformAdapter';
import {useDeploymentModeStore} from '../stores/deploymentModeStore';
import {useAuthStore} from '../stores/authStore';
/** One adapter per account/service lifetime. Frames never import this module. */
export function createHostPlatform():PlatformAdapter {
 const state=()=>useDeploymentModeStore.getState();
 const boot=window.top===window.self?window.__HG_PLATFORM__:undefined;
 const kind=boot?.platform==='electron'?boot.platform:
  state().isDesktop?'unsupported':'web';
 const capabilities=()=>projectRuntimeCapabilities(kind,state().provisionMode,
  state().provisionMode==='dual'?state().localReady && state().localService?.ready===true:
   state().localService?.ready===true);
 const adapter=kind==='electron'
  ?createNativePlatform(boot!,capabilities):createBrowserPlatform(capabilities);
 const previousUser=useAuthStore.getState().authUser?.user_id;
 const previousServer=state().serverBase;
 let closed=false;
 const close=()=>{if(closed)return;closed=true;offAuth();offMode();adapter.dispose();};
 const offAuth=useAuthStore.subscribe(next=>{if(next.authUser?.user_id!==previousUser || next.loggingOut || next.authExpiredUrl)close();});
 const offMode=useDeploymentModeStore.subscribe(next=>{if(next.serverBase!==previousServer)close();});
 return {...adapter,
  async openExternal(url,signal,revalidate){if(!capabilities().openExternal)throw new Error('host_incompatible');return adapter.openExternal(url,signal,revalidate);},
  async pickFile(signal){if(!capabilities().pickFile)throw new Error('host_incompatible');return adapter.pickFile(signal);},
  async saveFile(name,content,signal){if(!capabilities().saveFile)throw new Error('host_incompatible');return adapter.saveFile(name,content,signal);},
  dispose:close};
}

function createBrowserPlatform(capabilities: ()=>RuntimeCapabilities): PlatformAdapter {
 const files=new Map<string,File>(),cancelPickers=new Set<()=>void>();let ended=false;
 const check=(signal?:AbortSignal)=>{assertActive(signal);if(ended)throw new Error('session_changed');};
 return {
  runtimeCapabilities:capabilities,
  async openExternal(raw,signal,revalidate){check(signal);
   const url=safePlatformUrl(raw);
   const opened=window.open('about:blank','_blank');
   if(!opened)throw new Error('popup_blocked');
   opened.opener=null;opened.document.body.textContent='Authorizing application link...';
   try{await revalidate?.();check(signal);
    if(opened.closed)throw new Error('cancelled');
    const link=opened.document.createElement('a');link.href=url;
    link.rel='noopener noreferrer';link.referrerPolicy='no-referrer';
    opened.document.body.replaceChildren(link);link.click();
   }catch(error){opened.close();throw error;}
  },
  pickFile(signal){check(signal);
   if(files.size>=64)return Promise.reject(new Error('resource_limit'));
   return new Promise((resolve,reject)=>{
    const input=document.createElement('input');input.type='file';input.hidden=true;
    const timer=setTimeout(()=>finish(undefined,new Error('bridge_timeout')),120000);
    const abort=()=>finish(undefined,new Error('cancelled'));
    const finish=(file?:File,error?:Error)=>{
     clearTimeout(timer);cancelPickers.delete(abort);signal?.removeEventListener('abort',abort);input.remove();
     if(error){reject(error);return;}try{check(signal);}catch(error){reject(error);return;}
     if(!file){resolve(null);return;}
     if(file.size>PLATFORM_FILE_LIMIT){reject(new Error('file_too_large'));return;}
     const handle=randomUUID();files.set(handle,file);resolve({handle,name:file.name,size:file.size});
    };
    input.onchange=()=>finish(input.files?.[0]);input.oncancel=()=>finish();
    cancelPickers.add(abort);signal?.addEventListener('abort',abort,{once:true});document.body.append(input);input.click();
   });
  },
  async readFile(handle,signal){check(signal);const file=files.get(handle);
   if(!file)throw new Error('permission_denied');return file;},
  async saveFile(name,content,signal){check(signal);safeFileName(name);
   if(content.size>PLATFORM_FILE_LIMIT)throw new Error('file_too_large');
   saveBlob(content,name);return true;},
  releaseFile(handle){files.delete(handle);},
  reset(){cancelPickers.forEach(cancel=>cancel());cancelPickers.clear();files.clear();},
  dispose(){ended=true;cancelPickers.forEach(cancel=>cancel());cancelPickers.clear();files.clear();},
 };
}

function createNativePlatform(boot:PlatformBootstrap,capabilities:()=>RuntimeCapabilities):PlatformAdapter {
 let disposed=false;
 const pending=new Set<AbortController>(),handles=new Set<string>();
 async function request<T>(params:unknown,signal?:AbortSignal):Promise<T>{
  assertActive(signal);if(disposed)throw new Error('session_changed');
  const controller=new AbortController();pending.add(controller);
  const requestId=randomUUID().replaceAll('-','');
  controller.signal.addEventListener('abort',()=>{
   void fetch('/__desktop/workbench/platform',{method:'POST',keepalive:true,
    headers:{'Content-Type':'application/json','X-Workbench-Native':boot.key},
    body:JSON.stringify({op:'cancel',requestId})}).catch(()=>{/* native epoch/expiry fences old state */});
  },{once:true});
  const cancel=()=>controller.abort();signal?.addEventListener('abort',cancel,{once:true});
  try {
   const response=await fetch('/__desktop/workbench/platform',{method:'POST',signal:controller.signal,
    headers:{'Content-Type':'application/json','X-Workbench-Native':boot.key},body:JSON.stringify({...params as Record<string,unknown>,requestId})});
   if(disposed)throw new Error('session_changed');assertActive(signal);
   if(!response.ok){let code='bridge_error';try{code=(await response.json()).code || code;}catch{/* no body */}
    throw new Error(/^[a-z_]{1,64}$/.test(code)?code:'bridge_error');}
   return await response.json() as T;
  } finally {pending.delete(controller);signal?.removeEventListener('abort',cancel);}
 }
 const release=(handle:string)=>{
  handles.delete(handle);
  void fetch('/__desktop/workbench/platform',{method:'POST',keepalive:true,
   headers:{'Content-Type':'application/json','X-Workbench-Native':boot.key},
   body:JSON.stringify({op:'releaseFile',handle})}).catch(()=>{/* native expiry fences unreachable grants */});
 };
 return {runtimeCapabilities:capabilities,
  async openExternal(url,signal,revalidate){await revalidate?.();assertActive(signal);await request({op:'openExternal',url:safePlatformUrl(url)},signal);},
  async pickFile(signal){
   const result=await request<PlatformFile|null>({op:'pickFile'},signal);
   if(result)handles.add(result.handle);return result;
  },
  async readFile(handle,signal){
   if(!handles.has(handle))throw new Error('permission_denied');
   const result=await request<{content:string}>({op:'readFile',handle},signal);
   const bytes=Uint8Array.from(atob(result.content),c=>c.charCodeAt(0));return new Blob([bytes]);
  },
  async saveFile(name,content,signal){
   safeFileName(name);const encoded=await encodeBlob(content);assertActive(signal);
   const result=await request<{saved:true}|null>({op:'saveFile',name,content:encoded},signal);return !!result?.saved;
  },
  releaseFile:release,
  reset(){for(const handle of handles)release(handle);pending.forEach(c=>c.abort());pending.clear();handles.clear();},
  dispose(){for(const handle of handles)release(handle);disposed=true;pending.forEach(c=>c.abort());pending.clear();handles.clear();},
 };
}
