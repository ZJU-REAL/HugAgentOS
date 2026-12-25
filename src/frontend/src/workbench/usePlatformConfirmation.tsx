import {t} from '../i18n';
import {useCallback,useEffect,useRef,useState} from 'react';
import {Modal} from 'antd';
import {HostButton} from './ui';
interface PlatformRequest {method:string;detail:string;perform:()=>Promise<unknown>}
/** One host confirmation at a time. Dismissal, abort and unmount reject it. */
export function usePendingConfirmation<Request,Result>(){
 const [pending,setPending]=useState<Request|null>(null);
 const active=useRef<{request:Request;resolve:(value:Result)=>void;reject:(error:Error)=>void;clear:()=>void}|null>(null);
 const take=useCallback(()=>{
  const item=active.current;active.current=null;setPending(null);item?.clear();
  return item;
 },[]);
 const cancel=useCallback(()=>{take()?.reject(new Error('cancelled'));},[take]);
 useEffect(()=>cancel,[cancel]);
 const ask=useCallback((request:Request,signal:AbortSignal)=>new Promise<Result>((resolve,reject)=>{
  if(signal.aborted){reject(new Error('cancelled'));return;}
  if(active.current){reject(new Error('confirmation_busy'));return;}
  signal.addEventListener('abort',cancel,{once:true});
  active.current={request,resolve,reject,clear:()=>signal.removeEventListener('abort',cancel)};
  setPending(()=>request);
 }),[cancel]);
 return {pending,ask,take,cancel};
}
/** perform executes directly inside a trusted host button click. */
export function usePlatformConfirmation(){
 const {pending,ask,take,cancel}=usePendingConfirmation<PlatformRequest,unknown>();
 const approve=useCallback((method:string,detail:string,perform:()=>Promise<unknown>,signal:AbortSignal)=>ask({method,detail,perform},signal),[ask]);
 const allow=(event:React.MouseEvent)=>{
  if(!event.nativeEvent.isTrusted)return;
  const item=take();if(!item)return;
  // Call before awaiting so Web user activation is still available.
  try{void item.request.perform().then(item.resolve,item.reject);}catch(error){item.reject(error instanceof Error?error:new Error('bridge_error'));}
 };
 return {approve,dialog:pending?<Modal open title={t(pending.method==='file.pick'?'选择设备文件并上传':pending.method==='file.save'?'保存文件':'打开外部链接')} centered width={400} onCancel={cancel} footer={<>
  <HostButton tone="text" onClick={cancel}>{t('取消')}</HostButton>
  <HostButton tone="primary" onClick={allow}>{t('继续')}</HostButton>
 </>}><p>{pending.detail}</p></Modal>:null};
}
