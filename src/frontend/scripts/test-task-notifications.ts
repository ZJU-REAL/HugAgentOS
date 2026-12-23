import assert from 'node:assert/strict';
import { configureReadSync, normalizeTaskStatus, taskIndicator, useTaskNotificationStore as store, type ObservedTask, type TaskNotice } from '../src/stores/taskNotificationStore';
const values=new Map<string,string>();
Object.assign(globalThis,{localStorage:{getItem:(k:string)=>values.get(k)??null,setItem:(k:string,v:string)=>values.set(k,v)}});
const notice=(status:TaskNotice['status'],extra:Partial<TaskNotice&ObservedTask>={}):TaskNotice&ObservedTask=>({key:'chat:a',id:'run-a',status,startedAt:1,updatedAt:2,seen:false,...extra});
store.getState().hydrate('user-a@server-a',0);
store.getState().observe([notice('completed')]);
assert.equal(taskIndicator(Object.values(store.getState().notices)).status,'completed');
store.getState().markSeen('chat:a','wrong-run');assert.equal(store.getState().notices['chat:a'].seen,false);
store.getState().markSeen('chat:a','run-a');assert.equal(store.getState().notices['chat:a'].seen,true);
store.getState().observe([notice('completed')]);assert.equal(store.getState().notices['chat:a'].seen,true,'duplicate polling keeps results read');
store.getState().hydrate('user-b@server-a',0);assert.deepEqual(store.getState().notices,{},'accounts are isolated');
store.getState().hydrate('user-a@server-b',0);assert.deepEqual(store.getState().notices,{},'backends are isolated');
store.getState().hydrate('user-a@server-a',0);assert.equal(store.getState().notices['chat:a'].seen,true,'read acknowledgement survives reload');
store.getState().observe([notice('running',{id:'run-b',startedAt:4,updatedAt:4})]);
store.getState().observe([notice('completed',{updatedAt:5})]);assert.equal(store.getState().notices['chat:a'].id,'run-b','a late old run cannot replace a new run');
store.getState().observe([notice('failed',{id:'run-b',startedAt:4,updatedAt:6})]);
assert.equal(taskIndicator(Object.values(store.getState().notices)).status,'failed');
store.getState().observe([notice('idle',{id:'run-c',startedAt:8,updatedAt:8})]);
assert.equal(taskIndicator(Object.values(store.getState().notices)).status,'idle','cancellation never shows success');
assert.equal(taskIndicator([notice('running')],true,true).status,'waiting','input/approval takes priority over live transport');
assert.equal(taskIndicator([notice('failed')],true).status,'failed','unhandled failures are visible while another task runs');
assert.equal(normalizeTaskStatus('needs_attention'),'waiting');assert.equal(normalizeTaskStatus('cancelled'),'idle');
store.getState().observe([notice('completed',{key:'personal:p',id:'p:1',startedAt:0,updatedAt:10})]);
store.getState().setPersonal(3,true);store.getState().readPersonal(5);
assert.equal(store.getState().personalUnread,0);assert.equal(store.getState().personalReplying,true,'reading messages keeps running state');
assert.equal(store.getState().notices['personal:p'].seen,false,'progress messages do not acknowledge an undelivered task result');
store.getState().observe([notice('completed',{key:'personal:p',id:'p:1',startedAt:0,updatedAt:10,messageId:'7'})]);
store.getState().readPersonal(7);assert.equal(store.getState().notices['personal:p'].seen,true,'delivered task result is read with its message');
store.getState().observe([notice('running',{key:'personal:p',id:'p:2',startedAt:0,updatedAt:12})]);
store.getState().observe(Array.from({length:2100},(_,i)=>notice('completed',{key:'chat:bulk'+i,id:'run'+i,updatedAt:i+100})));
assert.equal(Object.keys(store.getState().notices).length,2000,'memory is bounded as well as persisted state');
assert.equal(store.getState().notices['personal:p'].status,'running','retention preserves active tasks ahead of old results');
store.getState().hydrate('',0);assert.deepEqual(store.getState().notices,{},'logout clears reminders');
// Existing outcomes are acknowledged once; future completions remain unread.
values.set('hugagent.task-reminders.v1:legacy',JSON.stringify({notices:{'chat:a':notice('completed')},personalReadSeq:0}));
store.getState().hydrate('legacy',100);
assert.equal(store.getState().notices['chat:a'].seen,true,'legacy cached completion is read on upgrade');
store.getState().observe([notice('completed',{key:'chat:old',updatedAt:99})]);
assert.equal(store.getState().notices['chat:old'].seen,true,'first server snapshot does not light historical results');
store.getState().observe([notice('completed',{key:'chat:live',updatedAt:101})]);
assert.equal(store.getState().notices['chat:live'].seen,false,'a task completing after activation still notifies');
store.getState().establishPersonalBaseline(20);
store.getState().establishPersonalBaseline(21);
assert.equal(store.getState().personalReadSeq,20,'later polls cannot consume new messages');
store.getState().hydrate('',0);store.getState().hydrate('legacy',200);
assert.equal(store.getState().notices['chat:live'].seen,false,'reload does not acknowledge later completions');

// ── Server read state (shared by every client and backend) ──
const pushed:{chat:Array<[string,string,string|undefined]>;personal:number[]}={chat:[],personal:[]};
let failChat=false;let serverPersonal=0;
configureReadSync({
  chat:async(chatId,messageId,target)=>{pushed.chat.push([chatId,messageId,target]);if(failChat)throw new Error('offline');return {read_seq:1};},
  personal:async seq=>{pushed.personal.push(seq);serverPersonal=Math.max(serverPersonal,seq);return {read_seq:serverPersonal};},
});
const flush=()=>new Promise(resolve=>setTimeout(resolve,0));
// A fresh browser (new computer, cleared cache, the desktop app) has no local history at all.
store.getState().hydrate('server-read',Date.now());
store.getState().observe([notice('completed',{key:'chat:new',id:'run-new',messageId:'m-new',updatedAt:1,read:false})]);
assert.equal(store.getState().notices['chat:new'].seen,false,'a result the server says is unread lights up even before the local baseline');
store.getState().observe([notice('completed',{key:'chat:new',id:'run-new',messageId:'m-new',updatedAt:1,read:true})]);
assert.equal(store.getState().notices['chat:new'].seen,true,'a server read clears a local unseen result');
store.getState().observe([notice('completed',{key:'chat:local',id:'run-l',messageId:'m-l',updatedAt:Date.now()+1000,read:false,target:'local'})]);
failChat=true;store.getState().markSeen('chat:local','run-l');await flush();
assert.deepEqual(pushed.chat.at(-1),['local','m-l','local'],'mark-read goes to the backend that owns the chat');
const before=pushed.chat.length;failChat=false;
store.getState().observe([notice('completed',{key:'chat:local',id:'run-l',messageId:'m-l',updatedAt:Date.now()+1000,read:false,target:'local'})]);
assert.equal(store.getState().notices['chat:local'].seen,true,'an older server response cannot undo a local read');
await flush();assert.equal(pushed.chat.length,before+1,'the failed acknowledgement is retried');
store.getState().markSeen('chat:local','run-l');assert.equal(pushed.chat.length,before+1,'an acknowledged result is not sent twice');
store.getState().observe([notice('failed',{key:'chat:local',id:'run-l2',messageId:'m-l2',startedAt:5,updatedAt:Date.now()+2000,read:false,target:'local'})]);
assert.equal(store.getState().notices['chat:local'].seen,false,'a new run result is unread again');
// Personal Agent: the server position wins over a missing local one and is never moved back.
store.getState().applyPersonalServerRead(30);
store.getState().readPersonal(31);await flush();
assert.deepEqual(pushed.personal,[31],'reading a new reply moves the server position');
store.getState().applyPersonalServerRead(10);
assert.equal(store.getState().personalReadSeq,31,'an old server snapshot cannot un-read');
store.getState().readPersonal(31);await flush();
assert.deepEqual(pushed.personal,[31],'a confirmed position is not sent again');
store.getState().hydrate('',0);
console.log('PASS server read state: cross-client reads, optimistic acknowledgement, retry, dual-mode target, personal read seq');
