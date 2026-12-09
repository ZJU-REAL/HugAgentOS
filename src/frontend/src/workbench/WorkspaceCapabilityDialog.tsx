import {useCallback,useEffect,useRef,useState} from 'react';
import {Modal} from 'antd';
import {Check,FileText} from 'lucide-react';
import {List,Row} from '../components/ui';
import {HostButton} from './ui';
import {t} from '../i18n';
import type {HostConfirm,HostPrompt} from './capabilityHost';
interface Pending {prompt:HostPrompt;resolve:(id:string)=>void;reject:(error:Error)=>void;clear:()=>void}
const TITLES={approval:'批准插件能力',file:'选择供插件使用的文件',save:'保存插件文件',compose:'填写聊天草稿',navigate:'打开另一个应用'} as const;
export function useWorkspaceConfirmation(){
 const [pending,setPending]=useState<Pending|null>(null);
 const [selection,setSelection]=useState('');
 const active=useRef<Pending|null>(null);
 const cancel=useCallback(()=>{const p=active.current;active.current=null;setPending(null);if(p){p.clear();p.reject(new Error('cancelled'));}},[]);
 useEffect(()=>cancel,[cancel]);
 const confirm:HostConfirm=useCallback((prompt,signal)=>new Promise<string>((resolve,reject)=>{
  if(signal.aborted){reject(new Error('cancelled'));return;}
  if(active.current){reject(new Error('confirmation_busy'));return;}
  const onAbort=()=>cancel();
  const value={prompt,resolve,reject,clear:()=>signal.removeEventListener('abort',onAbort)};
  signal.addEventListener('abort',onAbort,{once:true});active.current=value;setSelection('');setPending(value);
 }),[cancel]);
 const allow=(event:React.MouseEvent)=>{
  if(!event.nativeEvent.isTrusted)return;
  const p=active.current;if(!p)return;
  if(p.prompt.kind==='file'&&!selection)return;
  active.current=null;p.clear();setPending(null);p.resolve(selection);
 };
 const dialog=pending?<Modal open centered width={400} title={t(TITLES[pending.prompt.kind])} onCancel={cancel} footer={<>
  <HostButton tone="text" onClick={cancel}>{t('取消')}</HostButton>
  <HostButton tone="primary" onClick={allow} disabled={pending.prompt.kind==='file'&&!selection}>{t('允许')}</HostButton>
 </>}>
  <p>{pending.prompt.detail}</p>
  {pending.prompt.files&&<div role="listbox" aria-label={t('文件')}><List>{pending.prompt.files.map(file=><Row key={file.fileId} icon={<FileText/>}
   title={file.name} selected={selection===file.fileId} end={selection===file.fileId&&<Check/>} onClick={()=>setSelection(file.fileId)}/>)}</List></div>}
 </Modal>:null;
 return {confirm,dialog};
}
