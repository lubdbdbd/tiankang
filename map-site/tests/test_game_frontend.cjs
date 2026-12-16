'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const requestIdSource = fs.readFileSync(path.join(__dirname,'../public/request-id.js'),'utf8').replace(/^export /gm,'');
const secretarySource = fs.readFileSync(path.join(__dirname,'../public/secretary-editor.js'),'utf8').replace(/^export /gm,'');
const source = requestIdSource + secretarySource + fs.readFileSync(path.join(__dirname,'../public/play.js'),'utf8').replace(/^import .*\r?\n/gm,'').replace(/^export /gm,'');
const html = fs.readFileSync(path.join(__dirname,'../public/play.html'),'utf8');
let checks = 0;
const tests = [];
const test = (name, run) => tests.push([name,run]);
const flush = async () => { for (let i=0;i<25;i++) await Promise.resolve(); };
const textOf = node => [node.textContent,...node.children.map(textOf)].filter(Boolean).join(' ');

class Node {
  constructor(tag='div') { this.tagName=tag.toUpperCase(); this.children=[]; this.listeners={}; this.dataset={}; this.value=''; this.hidden=false; this.disabled=false; this.attributes={}; this.textContent=''; this.replacements=0; this.scrollTop=0; this.scrollHeight=300; this.clientHeight=300; }
  set innerHTML(_) { throw new Error('Untrusted HTML insertion'); }
  setAttribute(key,value) { this.attributes[key]=String(value); }
  getAttribute(key) { return this.attributes[key] ?? null; }
  contains(node) { return node === this || this.children.some(child=>child.contains(node)); }
  focus() { this.focusCallback?.(); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.replacements++; this.children=children; }
  addEventListener(name,fn) { (this.listeners[name] ||= []).push(fn); }
  async dispatch(name,fields={}) { const event={currentTarget:this,target:this,preventDefault(){},stopPropagation(){},...fields}; for (const handler of this.listeners[name] || []) await handler(event); }
  querySelectorAll(selector) { const tags=selector.split(',').map(s=>s.toUpperCase()); return this.children.flatMap(child=>[...(tags.includes(child.tagName)?[child]:[]),...child.querySelectorAll(selector)]); }
  reportValidity() { return true; }
  showModal() { this.open=true; }
  close() { this.open=false; }
  requestSubmit() { return this.dispatch('submit'); }
  getBoundingClientRect() { return {left:10,top:10,right:300,bottom:500}; }
}
function clock() { let seq=0; const jobs=new Map(); return {jobs,schedule(fn,ms){const id=++seq;jobs.set(id,{fn,ms});return id;},cancel(id){jobs.delete(id);},async next(){const entry=jobs.entries().next().value;assert.ok(entry,'scheduled job');jobs.delete(entry[0]);await entry[1].fn();await flush();}}; }
function library() { const context=vm.createContext({AbortController,setTimeout,clearTimeout,document:undefined}); vm.runInContext(source+'\nglobalThis.exportsUnderTest={createPoller,createMutationClient,taskActions,readableText,element,mergeTaskSnapshots,secretaryConversation,gameViewState,mergeDirectMessages};',context);return context.exportsUnderTest; }
function environment({admin=false,joined=true,started=true,mobile=false}={}) {
  const nodes=new Map();
  for (const match of html.matchAll(/<([\w-]+)([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    const node=new Node(match[1]);
    for (const item of match[2].matchAll(/([\w-]+)="([^"]*)"/g)) { node.attributes[item[1]]=item[2]; if(item[1].startsWith('data-'))node.dataset[item[1].slice(5).replace(/-([a-z])/g,(_,letter)=>letter.toUpperCase())]=item[2]; }
    for(const key of ['hidden','disabled','inert'])node[key]=new RegExp('\\b'+key+'(?:\\s|$)').test(match[2]);
    nodes.set(match[3],node);
  }
  const tabs=['news','map','secretary'].map(name=>{const n=nodes.get('tab-'+name);n.dataset.view=name;return n;});
  for (const [form,ids] of Object.entries({'join-form':['join-heading','join-character','join-search','join-characters','join-submit'],'command-form':['command-text','command-send'],
    'game-layout':['news-panel','game-inline-map','secretary-panel'],'game-inline-map':['game-map-slot'],'game-map-slot':['game-map'],'news-panel':['news-list'],'map-dialog':['map-panel'],'map-panel':[],'secretary-panel':['secretary-messages','task-panel','command-form'],'join-panel':['join-form'],'game-waiting':['game-waiting-title','game-waiting-enter'],
    'secretary-form':['secretary-persona','secretary-photo','secretary-photo-select','secretary-photo-remove','secretary-save','secretary-default'],
    'contacts-dialog':['contacts-workspace'],'contacts-workspace':['contacts-list','conversation-panel','contacts-empty'],'conversation-panel':['conversation-name','conversation-history','direct-form'],'conversation-history':['conversation-messages'],'direct-form':['direct-text','direct-retry','direct-send']})) nodes.get(form).children=ids.map(id=>nodes.get(id));
  const state={game:{started,startedAt:started?1792500000000:null},player:joined?{id:'actor-player',characterId:'tkc-zhang-wei',name:'张伟'}:null,secretary:{prompt:'简明回应玩家。',revision:1,configured:true,confirmedSessionId:'session-test'},characters:[{id:'actor-player',characterId:'tkc-zhang-wei',name:'张伟',selectable:true},{id:'actor-npc',characterId:'tkc-qian-ge',name:'乾哥',selectable:true}],joinableCharacters:[{id:'selection-player',characterId:'tkc-zhang-wei',name:'张伟',selectable:true},{id:'selection-npc',characterId:'tkc-qian-ge',name:'乾哥',selectable:true}],news:[{id:1,title:'<img src=x onerror=alert(1)>',body:'机构发表声明。',createdAt:1792500000000}],messages:[{id:'msg-1',actorId:'actor-player',role:'secretary',text:'<script>danger()</script>',createdAt:1792500000000}],tasks:[],isAdmin:admin,config:{dailyBudgetCny:null,maxCallCny:0.1},worldRevision:1};
  const calls=[],events={},documentEvents={},timer=clock(); let failNext=false;
  const document={visibilityState:'visible',activeElement:null,createElement:tag=>{const node=new Node(tag);node.focusCallback=()=>{document.activeElement=node;};return node;},getElementById:id=>nodes.get(id),querySelector:selector=>nodes.get(selector.replace(/^#/,''))||null,querySelectorAll:selector=>selector==='[data-view]'||selector==='.game-tabs button'?tabs:[],addEventListener(name,fn){documentEvents[name]=fn;}};
  for(const node of nodes.values())node.focusCallback=()=>{document.activeElement=node;};
  const context=vm.createContext({document,window:{matchMedia:()=>({matches:mobile}),addEventListener(name,fn){events[name]=fn;}},accountReady:Promise.resolve(),currentUser:()=>({id:1}),AbortController,crypto:{randomUUID:()=>`request-${calls.length}`},setTimeout:timer.schedule,clearTimeout:timer.cancel,location:{replace(url){calls.push({redirect:url});}},fetch:async(url,options)=>{
    calls.push({url,options});if(failNext){failNext=false;throw new Error('network');}
    const endpoint=url.split('/api/game/')[1],payload=options.body?JSON.parse(options.body):{};
    if(endpoint==='join')state.player={id:'actor-player',characterId:payload.characterId,name:'张伟'};
    if(state.game?.started && !state.game.sessionId)state.game.sessionId='session-test';
    let result={taskId:'task-created'};
    if(endpoint==='bootstrap'){if(state.secretary?.configured && state.confirmSecretary!==false)state.secretary.confirmedSessionId=state.game?.sessionId;result=state;}
    else if(endpoint==='secretary'){state.secretary={prompt:payload.prompt,revision:(state.secretary?.revision||0)+1,configured:true,confirmedSessionId:state.game.sessionId,portraitUrl:null};result={secretary:state.secretary};}
    else if(endpoint==='command'&&state.commandTask)result={task:state.commandTask};
    else if(endpoint==='contacts')result={contacts:state.directContacts||[],unreadCount:(state.directContacts||[]).reduce((n,c)=>n+(c.unreadCount||0),0)};
    else if(endpoint.startsWith('conversation?')){
      const params=new URLSearchParams(endpoint.split('?')[1]),actorId=params.get('actorId');
      result=state.directThreads?.[actorId]||{contact:{id:actorId,name:actorId},messages:[],pending:false,error:'',hasMore:false,nextBefore:null};
      if(params.has('before'))result=state.olderThread||result;
      if(state.delayedThread?.actorId===actorId)await state.delayedThread.promise;
    }else if(endpoint==='direct-message'){
      const thread=state.directThreads[payload.actorId];
      const message={id:(thread.messages.at(-1)?.id||0)+1,fromActorId:state.player.id,toActorId:payload.actorId,isOwn:true,text:payload.text,createdAt:1792500000300};
      thread.messages.push(message);result={message,conversationId:payload.actorId};
    }else if(endpoint==='conversation/read'){
      const contact=(state.directContacts||[]).find(c=>c.id===payload.actorId);if(contact)contact.unreadCount=0;
      result={unreadCount:0,totalUnreadCount:(state.directContacts||[]).reduce((n,c)=>n+(c.unreadCount||0),0)};
    }else if(endpoint==='conversation/retry'){
      const thread=state.directThreads[payload.actorId];thread.retryMessageId=null;thread.error='';thread.pending=true;
      if(state.delayedRetry)await state.delayedRetry;
      result={ok:true,messageId:payload.messageId};
    }
    return {ok:true,status:200,json:async()=>JSON.parse(JSON.stringify(result))};
  },URLSearchParams});
  vm.runInContext(source+'\nglobalThis.exportsUnderTest={createPoller,createMutationClient,taskActions,readableText,element,mergeTaskSnapshots,secretaryConversation,gameViewState,mergeDirectMessages,characterPortrait};',context);
  return {nodes,state,calls,timer,document,events,documentEvents,fail(){failNext=true;},exports:context.exportsUnderTest};
}

test('task actions expose only player approval and retry states',()=>{
  const {taskActions}=library();
  assert.deepEqual(Array.from(taskActions({state:'awaiting_player'}),x=>x.label),['批准','拒绝']);
  assert.equal(taskActions({state:'awaiting_admin'}).length,0);
  assert.equal(taskActions({state:'failed'})[0].action,'retry');
  for(const state of ['queued','running','completed','rejected','waiting_budget'])assert.equal(taskActions({state}).length,0);
});
test('plan rendering keeps the readable summary and hides mechanical mutations',()=>{
  const {readableText}=library();
  assert.equal(readableText({summary:'请批准采购。',mutations:[{secret:'private'}]}),'请批准采购。');
  assert.equal(readableText({summary:'计划',steps:'malformed'}),'计划');
  assert.equal(readableText({message:'预算不足'}),'预算不足');
});
test('uncertain mutation retries reuse an idempotency key until confirmed',async()=>{
  const {createMutationClient}=library();let count=0;const sent=[];
  const mutate=createMutationClient(async(path,payload)=>{sent.push(payload.requestId);if(sent.length===1)throw Error('network');return {};},()=>`key-${++count}`);
  await assert.rejects(mutate('command',{text:'调查'}));await mutate('command',{text:'调查'});await mutate('command',{text:'调查'});
  assert.deepEqual(sent,['key-1','key-1','key-2']);
});
test('polling aborts in flight and resumes immediately without duplicate timers',async()=>{
  const {createPoller}=library();const timer=clock();const signals=[];const deferred=[];
  const poller=createPoller(signal=>{signals.push(signal);return new Promise(resolve=>deferred.push(resolve));},{schedule:timer.schedule,cancel:timer.cancel});
  poller.start();poller.start();assert.equal(signals.length,1);poller.stop();assert.equal(signals[0].aborted,true);poller.start();assert.equal(signals.length,2);deferred[0]();await flush();assert.equal(timer.jobs.size,0);deferred[1]();await flush();assert.equal(timer.jobs.size,1);poller.stop();assert.equal(timer.jobs.size,0);
});
test('polling backs off failures and schedules only after a request settles',async()=>{
  const {createPoller}=library();const timer=clock();let calls=0,errors=0;
  const poller=createPoller(async()=>{calls++;if(calls===1)throw Error('offline');},{delay:5000,schedule:timer.schedule,cancel:timer.cancel,onError:()=>errors++});
  poller.start();await flush();assert.equal(errors,1);assert.equal([...timer.jobs.values()][0].ms,10000);await timer.next();assert.equal(calls,2);assert.equal([...timer.jobs.values()][0].ms,5000);poller.stop();
});
test('same snapshot preserves message nodes, in-progress text, selection and focus',async()=>{
  const e=environment();await flush();const list=e.nodes.get('secretary-messages'), news=e.nodes.get('news-list');const message=list.children[0],changes=list.replacements,newsChanges=news.replacements;
  const input=e.nodes.get('command-text');input.value='尚未发送的指令';e.document.activeElement=input;
  await e.timer.next();assert.equal(list.replacements,changes);assert.equal(news.replacements,newsChanges);assert.equal(list.children[0],message);assert.equal(input.value,'尚未发送的指令');assert.equal(e.document.activeElement,input);
});
test('news and messages render hostile markup as literal text',async()=>{
  const e=environment();await flush();const article=e.nodes.get('news-list').children[0];assert.equal(article.children.find(n=>n.tagName==='H3').textContent,'<img src=x onerror=alert(1)>');assert.equal(article.querySelectorAll('img').length,0);const message=e.nodes.get('secretary-messages').children[0];assert.equal(message.children[1].textContent,'<script>danger()</script>');
});
test('news cards retain round publication numbers independently of database ids',async()=>{
  const e=environment();e.state.news=[{id:19,number:1,title:'较早新闻',body:'原有正文',createdAt:200},{id:42,number:2,body:'没有标题的完整正文。',createdAt:300}];await flush();
  const list=e.nodes.get('news-list');
  const numbers=()=>list.children.map(card=>card.children[0].children[0].textContent);
  assert.deepEqual(numbers(),['02','01']);assert.equal(list.children[0].className,'news-item');assert.equal(list.children[0].children[0].className,'news-meta');assert.equal(list.children[0].children[0].children[0].getAttribute('aria-label'),'新闻 2');assert.equal(list.children[0].children.find(n=>n.tagName==='P').textContent,'没有标题的完整正文。');
  e.state.news.push({id:43,number:3,title:'新新闻',body:'新消息正文',createdAt:400});await e.timer.next();assert.deepEqual(numbers(),['03','02','01']);
  e.state.news=[e.state.news[0]];await e.timer.next();assert.deepEqual(numbers(),['01']);assert.equal(e.nodes.get('news-count').textContent,'1');
  e.state.news=[{id:99,number:1,title:'另一局新闻',body:'新一局正文',createdAt:500}];await e.timer.next();assert.deepEqual(numbers(),['01']);
});
test('news numbers and timestamps share one compact header with chronological tie-breaking',async()=>{
  const e=environment();e.state.news=[{id:1,title:'标题',body:'第一段\n第二段',createdAt:300},{id:2,body:'同一时间的后发布消息',createdAt:300}];await flush();
  const cards=e.nodes.get('news-list').children;assert.deepEqual(cards.map(card=>card.dataset.newsId),[2,1]);
  const header=cards[1].children[0];assert.equal(header.tagName,'HEADER');assert.equal(header.children[1].tagName,'TIME');assert.ok(header.children[1].dateTime);assert.equal(cards[1].children.find(n=>n.tagName==='P').textContent,'第一段\n第二段');
});
test('secretary contact requests retain the existing text-only command',async()=>{
  const e=environment();await flush();e.nodes.get('command-text').value='请联系乾哥询问养鸡场近况';await e.nodes.get('command-form').dispatch('submit');const call=e.calls.find(c=>c.url?.endsWith('/command'));const payload=JSON.parse(call.options.body);assert.deepEqual(Object.keys(payload).sort(),['requestId','text']);assert.equal(payload.text,'请联系乾哥询问养鸡场近况');assert.equal(e.nodes.get('command-text').value,'');assert.equal(e.nodes.get('command-send').disabled,false);assert.ok(!e.calls.some(c=>c.url?.endsWith('/secretary')));
});
test('failed command keeps its text for a safe retry',async()=>{
  const e=environment();await flush();e.nodes.get('command-text').value='查看合同';e.fail();await e.nodes.get('command-form').dispatch('submit');assert.equal(e.nodes.get('command-text').value,'查看合同');assert.equal(e.nodes.get('command-send').disabled,false);assert.equal(e.nodes.get('game-error-bar').hidden,false);
});
test('acknowledged queued tasks remain visible until a newer completed snapshot arrives',async()=>{
  const e=environment();await flush();e.state.commandTask={id:'task-queued',actorId:'actor-player',text:'寻找委托',state:'queued',phase:'interpret',createdAt:100,updatedAt:100};e.nodes.get('command-text').value='寻找委托';await e.nodes.get('command-form').dispatch('submit');assert.equal(e.nodes.get('task-count').textContent,'1');assert.equal(e.nodes.get('task-panel').open,true);assert.equal(e.nodes.get('task-list').children[0].children[1].textContent,'等待处理');
  e.state.tasks=[{...e.state.commandTask,state:'completed',phase:'done',updatedAt:200,hasAction:true,taskTitle:'寻找委托',resolution:{outcome:'success',summary:'已找到委托。',durationMinutes:30,costs:[]},message:'这是秘书在聊天中的完整回复。'}];e.state.messages.push({id:'msg-completed',actorId:'actor-player',role:'secretary',text:'已找到委托。',createdAt:200});await e.timer.next();assert.equal(e.nodes.get('task-count').textContent,'0');assert.equal(e.nodes.get('task-list').children[0].children[1].children[1].textContent,'已完成');assert.doesNotMatch(textOf(e.nodes.get('task-list')),/完整回复/);const messages=e.nodes.get('secretary-messages');assert.equal(messages.children.at(-1).children[1].textContent,'已找到委托。');const writes=messages.replacements;await e.timer.next();assert.equal(messages.replacements,writes);assert.equal(messages.children.at(-1).children[1].textContent,'已找到委托。');
});
test('a stale task snapshot cannot replace a newer response',()=>{
  const {mergeTaskSnapshots}=library();const merged=mergeTaskSnapshots([{id:'task',updatedAt:200,state:'completed'}],[{id:'task',updatedAt:100,state:'queued'},{id:'second',updatedAt:100,state:'queued'}]);assert.equal(merged.find(x=>x.id==='task').state,'completed');assert.equal(merged.length,2);
});
test('conversation processing never increments real tasks and several turns retain one goal',async()=>{
  const e=environment();await flush();
  for(let turn=0;turn<3;turn++){
    e.state.commandTask={id:'processing-'+turn,actorId:'actor-player',playerTask:false,state:'queued',phase:'secretary',text:'补充广告内容',createdAt:turn+1,updatedAt:turn+1};
    e.nodes.get('command-text').value='补充广告内容';await e.nodes.get('command-form').dispatch('submit');
    assert.equal(e.nodes.get('task-count').textContent,'0');assert.doesNotMatch(textOf(e.nodes.get('task-list')),/补充广告内容/);
  }
  e.state.tasks=[{id:'one-goal',operationTaskId:'processing-2',actorId:'actor-player',playerTask:true,kind:'player_task',hasAction:true,state:'awaiting_input',taskTitle:'刊登修伞广告',createdAt:1,updatedAt:20}];
  await e.timer.next();assert.equal(e.nodes.get('task-count').textContent,'1');assert.match(textOf(e.nodes.get('task-list')),/等待补充/);
  e.state.tasks=[{...e.state.tasks[0],state:'completed',updatedAt:30}];
  await e.timer.next();assert.equal(e.nodes.get('task-count').textContent,'0');assert.match(textOf(e.nodes.get('task-list')),/已结束 1/);assert.doesNotMatch(textOf(e.nodes.get('task-list')),/已结束 3/);
});
test('a grouped goal sends approval to its current waiting operation',async()=>{
  const e=environment();e.state.tasks=[{id:'one-goal',operationTaskId:'waiting-operation',actorId:'actor-player',playerTask:true,kind:'player_task',hasAction:true,state:'awaiting_player',taskTitle:'刊登广告',createdAt:1,updatedAt:20}];
  await flush();const approve=e.nodes.get('task-list').querySelectorAll('button')[0];await approve.dispatch('click');
  const call=e.calls.find(call=>call.url?.endsWith('/approve'));assert.equal(JSON.parse(call.options.body).taskId,'waiting-operation');
});
test('completed conversations disappear from tasks while failed processing retains a retry',async()=>{
  const e=environment();e.state.tasks=[
    {id:'chat',actorId:'actor-player',state:'completed',phase:'done',hasAction:false,text:'你好',message:'你好，先生'},
    {id:'configure',actorId:'actor-player',state:'completed',phase:'done',hasAction:false,text:'以后简短回答',message:'已更新秘书设置'},
    {id:'contact',actorId:'actor-player',state:'completed',phase:'done',hasAction:false,text:'联系乾哥',message:'已传话'},
    {id:'failed',actorId:'actor-player',state:'failed',phase:'secretary',hasAction:false,text:'查看合同',error:'处理暂时失败'},
  ];await flush();
  const list=e.nodes.get('task-list');assert.equal(list.children.length,1);assert.equal(list.children[0].dataset.taskId,'failed');
  assert.doesNotMatch(textOf(list),/你好|更新秘书|已传话/);assert.equal(e.nodes.get('task-count').textContent,'1');
  assert.equal(list.querySelectorAll('button')[0].textContent,'重试');await list.querySelectorAll('button')[0].dispatch('click');
  assert.equal(JSON.parse(e.calls.find(call=>call.url?.endsWith('/retry')).options.body).taskId,'failed');
});
test('task cards show director progress and actual resolution with completed actions in a retained archive',async()=>{
  const e=environment();e.state.tasks=[
    {id:'finished',actorId:'actor-player',state:'completed',phase:'done',hasAction:true,taskTitle:'调查码头',text:'聊天中的详细要求',message:'秘书的完整聊天答复',updatedAt:300,resolution:{outcome:'partial',summary:'查明了船只去向。',durationMinutes:45,costs:[{actorId:'actor-player',resource:'人情',amount:1}]}},
    {id:'reviewing',actorId:'actor-player',state:'running',phase:'action_review',hasAction:true,taskTitle:'调查仓库',text:'详细聊天内容',createdAt:100},
  ];await flush();const list=e.nodes.get('task-list');
  assert.equal(list.children[0].dataset.taskId,'reviewing');assert.match(textOf(list.children[0]),/正在确认结果/);assert.equal(list.children[1].tagName,'DETAILS');assert.equal(list.children[1].open,false);
  assert.match(textOf(list.children[1]),/部分完成.*查明了船只去向.*耗时 45 分钟.*人情 −1/);assert.doesNotMatch(textOf(list),/详细聊天|完整聊天/);
  list.children[1].open=true;await list.children[1].dispatch('toggle');e.state.tasks[1].state='queued';await e.timer.next();assert.equal(list.children[1].open,true);
});
test('character choice uses the stable character id, then reveals the game',async()=>{
  const e=environment({joined:false});await flush();assert.equal(e.nodes.get('join-panel').hidden,false);assert.equal(e.nodes.get('game-layout').hidden,true);e.nodes.get('join-character').value='tkc-zhang-wei';await e.nodes.get('join-form').dispatch('submit');const body=JSON.parse(e.calls.find(c=>c.url?.endsWith('/join')).options.body);assert.equal(body.characterId,'tkc-zhang-wei');assert.equal(e.nodes.get('join-panel').hidden,true);assert.equal(e.nodes.get('game-layout').hidden,false);
});
test('role cards search names and source hints, retain selection through searches and join by their stable id',async()=>{
  const e=environment({joined:false});e.state.joinableCharacters=[
    {characterId:'identity-bookshop',name:'凌慕老书店老板',hint:'书店掌柜',profileTitles:[{title:'秋亭'}]},
    {characterId:'identity-mayor',name:'天康城市长',hint:'市政办公'},
  ];await flush();const list=e.nodes.get('join-characters'),search=e.nodes.get('join-search'),submit=e.nodes.get('join-submit');
  assert.equal(list.children.length,2);assert.equal(submit.disabled,true);assert.equal(e.nodes.get('join-character').hidden,true);
  const radio=list.querySelectorAll('input')[1];await radio.dispatch('change');
  assert.equal(e.nodes.get('join-character').value,'identity-mayor');assert.equal(submit.disabled,false);assert.equal(e.nodes.get('join-selected').textContent,'天康城市长');
  search.value=' 秋亭 ';await search.dispatch('input');assert.equal(list.children.length,1);assert.match(textOf(list),/凌慕老书店老板/);assert.equal(e.nodes.get('join-character').value,'identity-mayor');
  search.value='不存在';await search.dispatch('input');assert.equal(list.children.length,0);assert.equal(e.nodes.get('join-no-match').hidden,false);assert.equal(e.nodes.get('join-empty').hidden,true);
  search.value='市政';await search.dispatch('input');assert.equal(list.children.length,1);assert.equal(list.querySelectorAll('input')[0].checked,true);
  const original=list.children[0],writes=list.replacements;await e.timer.next();assert.equal(list.children[0],original);assert.equal(list.replacements,writes);assert.equal(search.value,'市政');
  await e.nodes.get('join-form').dispatch('submit');assert.equal(JSON.parse(e.calls.find(call=>call.url?.endsWith('/join')).options.body).characterId,'identity-mayor');
});
test('candidate removal clears the selected card and a paused game disables all visible role choices',async()=>{
  const e=environment({joined:false});await flush();const list=e.nodes.get('join-characters');await list.querySelectorAll('input')[0].dispatch('change');
  e.state.game.paused=true;await e.timer.next();assert.equal(e.nodes.get('join-search').disabled,true);assert.equal(e.nodes.get('join-submit').disabled,true);assert.ok(list.querySelectorAll('input').every(input=>input.disabled));
  e.state.game.paused=false;e.state.joinableCharacters=e.state.joinableCharacters.slice(1);await e.timer.next();
  assert.equal(e.nodes.get('join-character').value,'');assert.equal(e.nodes.get('join-selected').textContent,'');assert.equal(e.nodes.get('join-submit').disabled,true);assert.equal(list.querySelectorAll('input')[0].checked,false);
  await e.nodes.get('join-form').dispatch('submit');assert.ok(!e.calls.some(call=>call.url?.endsWith('/join')));
});
test('the owner management link uses the existing console without fetching a duplicate admin workspace',async()=>{
  const admin=environment({admin:true});await flush();const link=admin.nodes.get('admin-open');assert.equal(link.hidden,false);assert.equal(link.tagName,'A');assert.equal(link.getAttribute('href'),'/admin.html');
  await admin.timer.next();assert.ok(!admin.calls.some(call=>call.url?.includes('/api/game/admin/')));
  const player=environment();await flush();assert.equal(player.nodes.get('admin-open').hidden,true);
  for(const id of ['admin-dialog','admin-panel','admin-decisions','admin-close','budget-form','daily-budget','max-call','resource-form','resource-actor','resource-name','resource-balance','resource-reason','admin-status'])assert.equal(admin.nodes.has(id),false);
  assert.ok(!source.includes("request('admin/"));assert.ok(!source.includes("mutate('admin/"));
  link.focus();admin.state.isAdmin=false;await admin.timer.next();assert.equal(link.hidden,true);assert.equal(admin.document.activeElement,admin.nodes.get('game-root'));
});
test('first entry asks for a personal secretary before enabling commands',async()=>{
  const e=environment();e.state.secretary=null;await flush();assert.equal(e.nodes.get('secretary-dialog').open,true);assert.equal(e.nodes.get('command-send').disabled,true);e.nodes.get('command-text').value='你好';await e.nodes.get('command-form').dispatch('submit');assert.ok(!e.calls.some(c=>c.url?.endsWith('/command')));
  await e.nodes.get('secretary-default').dispatch('click');await flush();assert.ok(e.calls.some(c=>c.url?.endsWith('/secretary')));assert.equal(e.nodes.get('command-send').disabled,false);assert.equal(e.nodes.get('secretary-dialog').open,false);
});
test('only the player and their own secretary messages appear in the secretary thread',async()=>{
  const e=environment();e.state.messages=[{id:'self',role:'player',text:'请代为联系乾哥',createdAt:1},{id:'reply',role:'secretary',text:'已收到，我会联系。',createdAt:2},{id:'foreign',role:'character',actorId:'actor-npc',text:'NPC直接发话',createdAt:3},{id:'legacy',role:'npc',actorId:'actor-npc',text:'旧NPC私信',createdAt:4},{id:'other-secretary',role:'secretary',actorId:'someone-else',text:'其他秘书',createdAt:5}];await flush();const log=e.nodes.get('secretary-messages');assert.equal(log.children.length,2);assert.equal(log.children[0].children[0].children[0].textContent,'张伟');assert.equal(log.children[1].children[0].children[0].textContent,'秘书');assert.ok(!textOf(log).includes('NPC直接发话'));assert.ok(!textOf(log).includes('其他秘书'));const before=log.replacements;e.state.messages.push({id:'more-world',role:'character',text:'世界联系',createdAt:6});await e.timer.next();assert.equal(log.replacements,before);
});
test('secretary prompt changes use the same text-only conversation command',async()=>{
  const e=environment();await flush();e.nodes.get('command-text').value='以后请简短回答，并记住称呼我先生';await e.nodes.get('command-form').dispatch('submit');const payload=JSON.parse(e.calls.find(c=>c.url?.endsWith('/command')).options.body);assert.deepEqual(Object.keys(payload).sort(),['requestId','text']);assert.equal(payload.text,'以后请简短回答，并记住称呼我先生');assert.ok(!e.calls.some(c=>c.url?.endsWith('/secretary')));
});
test('the personal secretary editor is separate from command and contact composers',()=>{
  for(const id of ['command-target','target-preview','secretary-edit'])assert.ok(!html.includes(`id="${id}"`));assert.ok(html.includes('id="secretary-form"'));assert.ok(html.includes('id="secretary-photo"'));assert.ok(source.includes("mutate('secretary'"));assert.ok(!source.includes("mutate('command',{text,..."));assert.match(html,/<h2 id="secretary-heading">秘书<\/h2>/);
});
test('global NPC tasks do not enter the player secretary task list',async()=>{
  const e=environment({admin:true});e.state.tasks=[{id:'npc-private',actorId:'actor-npc',state:'running',text:'别人的内部事务',createdAt:1,updatedAt:1},{id:'own-task',actorId:'actor-player',state:'queued',text:'自己的委托',createdAt:2,updatedAt:2}];await flush();assert.equal(e.nodes.get('task-count').textContent,'1');assert.match(textOf(e.nodes.get('task-list')),/自己的委托/);assert.ok(!textOf(e.nodes.get('task-list')).includes('别人的内部事务'));
});
test('the existing management console stays reachable before selecting a character',async()=>{
  const e=environment({admin:true,joined:false});await flush();assert.equal(e.nodes.get('game-layout').hidden,true);assert.equal(e.nodes.get('admin-open').hidden,false);assert.equal(e.nodes.get('admin-open').getAttribute('href'),'/admin.html');
});
test('only backend final-profile candidates become join options',async()=>{
  const e=environment({joined:false});e.state.joinableCharacters=[{...e.state.joinableCharacters[0],selectable:false}];e.state.characters.push({id:'world-only',characterId:'world-unwritten',name:'未定档人物',selectable:true});await flush();assert.deepEqual(e.nodes.get('join-character').children.map(x=>x.value),['','tkc-zhang-wei']);delete e.state.joinableCharacters;await e.timer.next();assert.deepEqual(e.nodes.get('join-character').children.map(x=>x.value),['']);assert.equal(e.nodes.get('join-submit').disabled,true);assert.equal(e.nodes.get('join-empty').hidden,false);
});
test('an empty finalized list cannot submit and links to the existing character system',async()=>{
  const e=environment({joined:false});e.state.joinableCharacters=[];await flush();assert.equal(e.nodes.get('join-character').disabled,true);assert.equal(e.nodes.get('join-submit').disabled,true);assert.equal(e.nodes.get('join-empty').hidden,false);await e.nodes.get('join-form').dispatch('submit');assert.ok(!e.calls.some(c=>c.url?.endsWith('/join')));assert.match(html,/<p id="join-empty"[^>]*>暂无可认领角色。<a href="\/characters.html">进入角色系统<\/a>/);e.state.joinableCharacters=[{characterId:'written-finalized',name:'定档人物'}];await e.timer.next();assert.equal(e.nodes.get('join-character').disabled,false);assert.equal(e.nodes.get('join-submit').disabled,true);assert.equal(e.nodes.get('join-empty').hidden,true);
});
test('an invalid existing binding returns to claiming only finalized profiles',async()=>{
  const e=environment();await flush();e.state.player=null;e.state.needsClaim=true;e.state.joinableCharacters=[{characterId:'reclaim-final',name:'重新认领人物'}];await e.timer.next();assert.equal(e.nodes.get('game-layout').hidden,true);assert.equal(e.nodes.get('join-panel').hidden,false);assert.equal(e.nodes.get('player-name').textContent,'');assert.deepEqual(e.nodes.get('join-character').children.map(x=>x.value),['','reclaim-final']);
});
test('a finalized authored profile joins by stable character id without entering the world prematurely',async()=>{
  const e=environment({joined:false});e.state.joinableCharacters=[{id:'selection-custom',characterId:'custom-character-stable',name:'新建人物',selectable:true}];await flush();assert.deepEqual(e.nodes.get('join-character').children.map(x=>x.value),['','custom-character-stable']);e.nodes.get('join-character').value='custom-character-stable';await e.nodes.get('join-form').dispatch('submit');assert.equal(JSON.parse(e.calls.find(c=>c.url?.endsWith('/join')).options.body).characterId,'custom-character-stable');
});
test('candidate changes and empty lists preserve unsent secretary text and clear invalid choices',async()=>{
  const e=environment({joined:false});e.state.joinableCharacters=[];await flush();assert.deepEqual(e.nodes.get('join-character').children.map(x=>x.value),['']);const input=e.nodes.get('command-text');input.value='待发送';e.document.activeElement=input;e.state.joinableCharacters=[{id:'new-id',characterId:'new-character',name:'可选身份',selectable:true}];await e.timer.next();e.nodes.get('join-character').value='new-character';await e.timer.next();assert.equal(e.nodes.get('join-character').value,'new-character');e.state.joinableCharacters=[];await e.timer.next();assert.deepEqual(e.nodes.get('join-character').children.map(x=>x.value),['']);assert.equal(e.nodes.get('join-character').value,'');assert.equal(input.value,'待发送');assert.equal(e.document.activeElement,input);
});
test('world factions and actors never become extra claimable identities',async()=>{
  const e=environment({admin:true,joined:false});e.state.joinableCharacters=[{id:'selection',characterId:'identity',name:'身份',selectable:true}];e.state.factions=[{id:'faction-xin',name:'鑫公司'}];await flush();assert.deepEqual(e.nodes.get('join-character').children.map(x=>x.value),['','identity']);assert.deepEqual(e.nodes.get('join-characters').querySelectorAll('input').map(input=>input.value),['identity']);
});
test('hidden-page polling stops and a visible page immediately reloads',async()=>{
  const e=environment();await flush();assert.equal(e.timer.jobs.size,1);e.document.visibilityState='hidden';e.documentEvents.visibilitychange();assert.equal(e.timer.jobs.size,0);const before=e.calls.length;e.document.visibilityState='visible';e.documentEvents.visibilitychange();await flush();assert.ok(e.calls.length>before);assert.equal(e.timer.jobs.size,1);e.events.pagehide();assert.equal(e.timer.jobs.size,0);
});
test('the map loads in the centre with three mobile views and a reusable full-screen view',async()=>{
  const e=environment();await flush();const map=e.nodes.get('game-map');assert.equal(map.getAttribute('src'),'/map.html?embed=1');assert.equal(e.nodes.get('game-layout').dataset.view,'map');await e.nodes.get('tab-news').dispatch('click');assert.equal(e.nodes.get('game-layout').dataset.view,'news');await e.nodes.get('tab-secretary').dispatch('click');assert.equal(e.nodes.get('game-layout').dataset.view,'secretary');await e.nodes.get('tab-map').dispatch('click');assert.equal(e.nodes.get('game-layout').dataset.view,'map');
  await e.nodes.get('map-open').dispatch('click');assert.equal(e.nodes.get('map-dialog').open,true);assert.equal(map.getAttribute('src'),'/map.html?embed=1');assert.equal(map.tabIndex,0);await e.nodes.get('map-close').dispatch('click');assert.equal(e.nodes.get('map-dialog').open,false);assert.equal(e.nodes.get('game-map'),map);
});

test('a closed game directs unbound players to character writing and refuses submissions',async()=>{
  const e=environment({started:false,joined:false});await flush();
  assert.equal(e.nodes.get('game-waiting').hidden,false);
  assert.equal(e.nodes.get('join-panel').hidden,true);
  assert.equal(e.nodes.get('game-layout').hidden,false);
  assert.equal(e.nodes.get('game-layout').inert,true);
  assert.equal(e.nodes.get('game-tabs').hidden,true);
  assert.equal(e.nodes.get('join-submit').disabled,true);
  assert.equal(e.nodes.get('command-send').disabled,true);
  assert.equal(e.nodes.get('game-map').getAttribute('src'),null);
  e.nodes.get('join-character').value='tkc-zhang-wei';
  e.nodes.get('command-text').value='现在出发';
  await e.nodes.get('join-form').dispatch('submit');
  await e.nodes.get('command-form').dispatch('submit');
  assert.ok(!e.calls.some(c=>c.url?.endsWith('/join')||c.url?.endsWith('/command')));
  assert.match(html,/id="game-waiting"[\s\S]*?游戏尚未开始[\s\S]*?href="\/characters.html">进入角色系统<\/a>/);
});

test('the game gate also applies to an existing binding and keeps private content empty',async()=>{
  const e=environment({started:false,joined:true});await flush();
  assert.equal(e.nodes.get('game-waiting').hidden,false);
  assert.equal(e.nodes.get('game-layout').hidden,false);
  assert.equal(e.nodes.get('game-layout').inert,true);
  assert.equal(e.nodes.get('player-name').textContent,'');
  assert.equal(e.nodes.get('news-count').textContent,'');
  assert.ok(!textOf(e.nodes.get('secretary-messages')).includes('<script>danger()</script>'));
  assert.equal(e.nodes.get('game-map').getAttribute('src'),null);
});

test('polling opens character claiming once the administrator starts the game',async()=>{
  const e=environment({started:false,joined:false});await flush();
  e.state.game={started:true,startedAt:1792500001000};await e.timer.next();
  assert.equal(e.nodes.get('game-waiting').hidden,true);
  assert.equal(e.nodes.get('join-panel').hidden,false);
  assert.equal(e.nodes.get('join-submit').disabled,true);
  assert.equal(e.nodes.get('game-layout').hidden,true);
  e.nodes.get('join-character').value='tkc-zhang-wei';await e.nodes.get('join-form').dispatch('submit');
  assert.equal(e.nodes.get('game-layout').hidden,false);
  assert.equal(e.nodes.get('game-map').getAttribute('src'),'/map.html?embed=1');
});

test('opening a new session clears old command drafts and starts with the map view',async()=>{
  const e=environment({started:false,joined:true});await flush();
  const text=e.nodes.get('command-text');text.value='未发送的指令';
  e.nodes.get('game-layout').dataset.view='secretary';
  e.state.game.started=true;await e.timer.next();
  assert.equal(e.nodes.get('game-waiting').hidden,true);
  assert.equal(e.nodes.get('game-layout').hidden,false);
  assert.equal(e.nodes.get('game-layout').dataset.view,'map');
  assert.equal(text.value,'');
  assert.equal(text.disabled,false);
});

test('missing lifecycle data stays closed and the home source is exactly the game source',async()=>{
  const e=environment({joined:false});delete e.state.game;await flush();
  assert.equal(e.nodes.get('game-waiting').hidden,false);
  assert.equal(e.nodes.get('join-panel').hidden,true);
  assert.equal(fs.readFileSync(path.join(__dirname,'../public/index.html'),'utf8'),html);
  assert.ok(!html.includes('总控台'));
  assert.match(html,/<a href="\/" aria-current="page">游戏<\/a>/);
  assert.match(html,/<a href="\/map.html">设定集查看<\/a>/);
});

test('initial loading keeps the real game background inert and all gameplay controls disabled',async()=>{
  const e=environment({started:false,joined:false});
  assert.equal(e.nodes.get('game-stage').dataset.state,'loading');
  assert.equal(e.nodes.get('game-layout').inert,true);
  assert.equal(e.nodes.get('game-layout').getAttribute('aria-hidden'),'true');
  for(const id of ['join-character','join-submit','command-text','command-send'])assert.equal(e.nodes.get(id).disabled,true);
  await flush();
  assert.equal(e.nodes.get('game-stage').dataset.state,'waiting');
  assert.equal(e.nodes.get('game-layout').hidden,false);
  assert.equal(e.nodes.get('game-map').getAttribute('src'),null);
  assert.equal(e.nodes.get('game-map').tabIndex,-1);
});

test('waiting keeps the three game surfaces inert beneath the named waiting panel',async()=>{
  const e=environment({started:false,joined:true});await flush();
  assert.deepEqual(e.nodes.get('game-layout').children.map(node=>node.attributes.id),['news-panel','game-inline-map','secretary-panel']);
  assert.match(html,/class="game-waiting-content" role="dialog" aria-modal="false" aria-labelledby="game-waiting-title"/);
  assert.ok(html.indexOf('id="game-stage"')>html.indexOf('id="admin-open"'));
  assert.equal(e.nodes.get('game-tabs').hidden,true);
  await e.nodes.get('tab-secretary').dispatch('click');
  assert.equal(e.nodes.get('game-layout').dataset.view,'map');
  assert.ok(!e.calls.some(call=>call.options?.method==='POST'));
  assert.ok(!textOf(e.nodes.get('secretary-messages')).includes('danger'));
});

test('waiting polling preserves focus on reachable administrator controls',async()=>{
  const e=environment({admin:true,started:false,joined:false});await flush();
  const control=e.nodes.get('admin-open');control.focus();
  await e.timer.next();
  assert.equal(e.document.activeElement,control);
  assert.equal(control.hidden,false);
  assert.equal(control.getAttribute('href'),'/admin.html');
  assert.equal(e.nodes.get('game-waiting').hidden,false);
});

test('an existing background focus moves onto the waiting action when the gate is closed',async()=>{
  const e=environment({started:false,joined:true});
  e.nodes.get('command-text').focus();await flush();
  assert.equal(e.document.activeElement,e.nodes.get('game-waiting-enter'));
  assert.equal(e.nodes.get('game-layout').inert,true);
  assert.equal(e.nodes.get('command-send').disabled,true);
});

test('opening and then claiming returns focus out of the disappearing waiting and claim panels',async()=>{
  const e=environment({started:false,joined:false});await flush();
  e.nodes.get('game-waiting-enter').focus();e.state.game.started=true;
  await e.timer.next();
  assert.equal(e.document.activeElement,e.nodes.get('join-heading'));
  assert.equal(e.nodes.get('game-stage').dataset.state,'joining');
  assert.equal(e.nodes.get('game-layout').hidden,true);
  e.nodes.get('join-character').value='tkc-zhang-wei';e.nodes.get('join-submit').focus();
  await e.nodes.get('join-form').dispatch('submit');
  assert.equal(e.document.activeElement,e.nodes.get('game-root'));
  assert.equal(e.nodes.get('game-stage').dataset.state,'playing');
  assert.equal(e.nodes.get('game-layout').inert,false);
  assert.equal(e.nodes.get('game-layout').getAttribute('aria-hidden'),'false');
  assert.equal(e.nodes.get('game-map').tabIndex,0);
});

test('the same read-only map iframe survives waiting polls, opening and claiming without reloading',async()=>{
  const e=environment({started:false,joined:false});await flush();
  const map=e.nodes.get('game-map'),writes=[],original=map.setAttribute.bind(map);
  map.setAttribute=(name,value)=>{writes.push([name,value]);original(name,value);};
  await e.timer.next();e.state.game.started=true;await e.timer.next();
  e.nodes.get('join-character').value='tkc-zhang-wei';await e.nodes.get('join-form').dispatch('submit');
  assert.equal(e.nodes.get('game-map'),map);
  assert.equal(writes.filter(([name])=>name==='src').length,1);
  assert.equal(map.getAttribute('src'),'/map.html?embed=1');
});

test('bootstrap failure leaves a disabled map background and the retry reaches the centered waiting state',async()=>{
  const e=environment({started:false,joined:false});e.fail();await flush();
  assert.equal(e.nodes.get('game-error-bar').hidden,false);
  assert.equal(e.nodes.get('game-stage').dataset.state,'loading');
  assert.equal(e.nodes.get('game-layout').inert,true);
  assert.equal(e.nodes.get('game-map').getAttribute('src'),null);
  assert.equal(e.nodes.get('command-send').disabled,true);
  await e.timer.next();
  assert.equal(e.nodes.get('game-error-bar').hidden,true);
  assert.equal(e.nodes.get('game-waiting').hidden,false);
  assert.equal(e.nodes.get('game-stage').dataset.state,'waiting');
  assert.ok(!e.calls.some(call=>call.options?.method==='POST'));
});

test('paused games keep the news and secretary readable while blocking commands and decisions',async()=>{
  const e=environment();e.state.game={...e.state.game,status:'paused',paused:true,sessionId:'round-1'};e.state.tasks=[{id:'approve-1',actorId:'actor-player',state:'awaiting_player',text:'批准行动'}];await flush();
  assert.equal(e.nodes.get('game-lifecycle-status').textContent,'游戏已暂停');assert.equal(e.nodes.get('command-send').disabled,true);assert.equal(e.nodes.get('game-layout').inert,false);assert.match(textOf(e.nodes.get('news-list')),/机构发表声明/);assert.match(textOf(e.nodes.get('secretary-messages')),/script/);
  e.nodes.get('command-text').value='暂停期间的指令';await e.nodes.get('command-form').dispatch('submit');const approve=e.nodes.get('task-list').querySelectorAll('button')[0];assert.equal(approve.disabled,true);await approve.dispatch('click');assert.ok(!e.calls.some(call=>call.options?.method==='POST'));
  e.state.game={...e.state.game,status:'running',paused:false};await e.timer.next();assert.equal(e.nodes.get('command-send').disabled,false);assert.equal(approve.disabled,false);assert.equal(e.nodes.get('command-text').value,'暂停期间的指令');assert.equal(e.nodes.get('game-lifecycle-status').hidden,true);
});
test('paused unbound players cannot claim a character and resume retains their choice',async()=>{
  const e=environment({joined:false});e.state.game={...e.state.game,status:'paused',paused:true,sessionId:'round-1'};await flush();const select=e.nodes.get('join-character');select.value='tkc-qian-ge';assert.equal(select.disabled,true);assert.equal(e.nodes.get('join-submit').disabled,true);await e.nodes.get('join-form').dispatch('submit');assert.ok(!e.calls.some(call=>call.url.endsWith('/join')));e.state.game={...e.state.game,status:'running',paused:false};await e.timer.next();assert.equal(select.disabled,false);assert.equal(select.value,'tkc-qian-ge');
});
test('a new round drops old acknowledged tasks, unsent commands and private conversation',async()=>{
  const e=environment();e.state.game={...e.state.game,sessionId:'round-1'};await flush();e.state.commandTask={id:'accepted-old',actorId:'actor-player',state:'queued',updatedAt:100,text:'上一轮任务'};e.nodes.get('command-text').value='上一轮指令';await e.nodes.get('command-form').dispatch('submit');assert.match(textOf(e.nodes.get('task-list')),/上一轮任务/);e.nodes.get('command-text').value='上一轮草稿';e.state.game={started:false,status:'not_started',sessionId:null};e.state.player=null;e.state.news=[];e.state.messages=[];e.state.tasks=[];await e.timer.next();assert.equal(e.nodes.get('command-text').value,'');assert.doesNotMatch(textOf(e.nodes.get('task-list')),/上一轮任务/);assert.doesNotMatch(textOf(e.nodes.get('secretary-messages')),/script/);e.state.game={started:true,startedAt:999,sessionId:'round-2',status:'running'};e.state.player={id:'actor-player',name:'张伟'};await e.timer.next();assert.doesNotMatch(textOf(e.nodes.get('task-list')),/上一轮任务/);assert.equal(e.nodes.get('task-count').textContent,'0');assert.equal(e.nodes.get('command-send').disabled,false);
});

function withContacts(e) {
  const contact={id:'actor-npc',name:'乾哥',portraitUrl:'/api/game/portraits/actor-npc',unreadCount:1,lastMessage:{id:2,text:'养鸡场今日照常开工。',createdAt:1792500000000,fromActorId:'actor-npc'}};
  const second={id:'actor-other',name:'杨果',portraitUrl:'/api/game/portraits/actor-other',unreadCount:0,lastMessage:null};
  e.state.directContacts=[contact,second];
  e.state.directThreads={
    'actor-npc':{contact,messages:[{id:1,fromActorId:'actor-player',toActorId:'actor-npc',isOwn:true,text:'近况如何？',createdAt:1792500000000},{id:2,fromActorId:'actor-npc',toActorId:'actor-player',isOwn:false,text:'养鸡场今日照常开工。',createdAt:1792500000100}],pending:false,error:'',hasMore:false,nextBefore:null},
    'actor-other':{contact:second,messages:[],pending:false,error:'',hasMore:false,nextBefore:null},
  };
  return e;
}
async function openContacts(e) { await flush(); await e.nodes.get('contacts-open').dispatch('click'); await flush(); await flush(); }
function contactRow(e,id) { return e.nodes.get('contacts-list').children.find(node=>node.dataset.contactId===id); }

test('the address book is visible and disabled until a player can enter a started game',async()=>{
  for(const options of [{started:false,joined:true},{started:true,joined:false}]){
    const e=withContacts(environment(options));await flush();
    assert.equal(e.nodes.get('contacts-open').hidden,false);assert.equal(e.nodes.get('contacts-open').disabled,true);
    await e.nodes.get('contacts-open').dispatch('click');assert.ok(!e.nodes.get('contacts-dialog').open);
    assert.ok(!e.calls.some(call=>call.url?.endsWith('/contacts')));
  }
});

test('contacts use only the known list, show canonical photos and read the displayed thread',async()=>{
  const e=withContacts(environment());e.state.characters.push({id:'world-only',name:'未认识的人'});
  await flush();assert.equal(e.nodes.get('contacts-unread').textContent,'1');assert.equal(e.nodes.get('contacts-unread').hidden,false);
  await openContacts(e);
  assert.equal(e.nodes.get('contacts-dialog').open,true);assert.equal(e.nodes.get('contacts-open').attributes['aria-expanded'],'true');
  assert.deepEqual(e.nodes.get('contacts-list').children.map(row=>row.dataset.contactId),['actor-npc','actor-other']);
  assert.ok(!textOf(e.nodes.get('contacts-list')).includes('未认识的人'));
  assert.equal(e.nodes.get('conversation-name').textContent,'乾哥');
  assert.equal(e.nodes.get('conversation-avatar').children[0].children[1].src,'/api/game/portraits/actor-npc');
  const log=e.nodes.get('conversation-messages');assert.equal(log.children.length,2);assert.equal(log.children[0].dataset.own,'true');assert.equal(log.children[1].dataset.own,'false');
  assert.match(textOf(log),/养鸡场今日照常开工/);
  const read=e.calls.find(call=>call.url?.endsWith('/conversation/read'));
  assert.deepEqual(JSON.parse(read.options.body),{actorId:'actor-npc',messageId:2,requestId:JSON.parse(read.options.body).requestId});
  assert.equal(e.nodes.get('contacts-unread').hidden,true);
  assert.ok(!e.calls.some(call=>call.url?.endsWith('/command')));
});

test('direct messages render hostile text literally and reject untrusted portrait URLs',async()=>{
  const e=withContacts(environment());
  e.state.directContacts[0].name='<img src=x onerror=alert(1)>';e.state.directThreads['actor-npc'].messages[1].text='<script>danger()</script>';
  await openContacts(e);
  assert.equal(e.nodes.get('conversation-name').textContent,'<img src=x onerror=alert(1)>');
  assert.match(textOf(e.nodes.get('conversation-messages')),/<script>danger\(\)<\/script>/);
  for(const portraitUrl of ['javascript:alert(1)','https://elsewhere.invalid/photo.png','data:image/svg+xml;base64,abc','/api/game/portraits/../../admin']){
    assert.equal(e.exports.characterPortrait({name:'乾哥',portraitUrl}).children.length,1);
  }
});

test('NPC portraits expose bounded generation states and retain the initial when an image fails',async()=>{
  const e=withContacts(environment());await flush();
  const pending=e.exports.characterPortrait({name:'乾哥',portraitState:'generating'});
  assert.equal(pending.dataset.state,'generating');assert.equal(pending.attributes['aria-busy'],'true');assert.equal(pending.title,'照片生成中');assert.equal(pending.children.length,1);
  const invalid=e.exports.characterPortrait({name:'乾哥',portraitState:'<script>danger()</script>'});
  assert.equal(invalid.dataset.state,'');assert.equal(invalid.attributes['aria-busy'],'false');
  const ready=e.exports.characterPortrait({name:'乾哥',portraitState:'ready',portraitUrl:'/api/game/portraits/actor-npc?v=3'});
  assert.equal(ready.children[1].src,'/api/game/portraits/actor-npc?v=3');
  await ready.children[1].dispatch('error');
  assert.equal(ready.children[1].hidden,true);assert.equal(ready.dataset.state,'failed');assert.equal(ready.title,'照片加载失败');assert.equal(ready.children[0].textContent,'乾');
});

test('portrait completion refreshes all visible contact photos without new messages or duplicate header reloads',async()=>{
  const e=withContacts(environment());
  Object.assign(e.state.directContacts[0],{portraitUrl:null,portraitState:'generating',portraitRevision:0});
  await openContacts(e);
  const avatar=e.nodes.get('conversation-avatar'),messages=e.nodes.get('conversation-messages');
  const initialHeader=avatar.replacements,initialMessages=messages.replacements;
  assert.equal(avatar.children[0].dataset.state,'generating');
  await e.timer.next();await e.timer.next();
  assert.equal(avatar.replacements,initialHeader);assert.equal(messages.replacements,initialMessages);
  Object.assign(e.state.directContacts[0],{portraitUrl:'/api/game/portraits/actor-npc?v=1',portraitState:'ready',portraitRevision:1});
  await e.timer.next();await e.timer.next();
  assert.equal(avatar.children[0].children[1].src,'/api/game/portraits/actor-npc?v=1');
  assert.equal(contactRow(e,'actor-npc').children[0].children[1].src,'/api/game/portraits/actor-npc?v=1');
  assert.equal(messages.children[1].children[0].children[1].src,'/api/game/portraits/actor-npc?v=1');
  assert.equal(messages.children.length,2);assert.equal(e.nodes.get('conversation-name').textContent,'乾哥');
  assert.equal(avatar.replacements,initialHeader+1);assert.equal(messages.replacements,initialMessages+1);
});

test('a transient photo loading failure retries the same persisted image on the next poll',async()=>{
  const e=withContacts(environment());await openContacts(e);
  const avatar=e.nodes.get('conversation-avatar'),messages=e.nodes.get('conversation-messages');
  const before=avatar.children[0],messageBefore=messages.children[1].children[0];
  await before.children[1].dispatch('error');await messageBefore.children[1].dispatch('error');
  await contactRow(e,'actor-npc').children[0].children[1].dispatch('error');
  assert.equal(before.dataset.state,'failed');
  await e.timer.next();await e.timer.next();
  assert.notEqual(avatar.children[0],before);assert.notEqual(messages.children[1].children[0],messageBefore);
  assert.equal(avatar.children[0].children[1].src,'/api/game/portraits/actor-npc');
  assert.equal(contactRow(e,'actor-npc').children[0].children[1].hidden,false);
  assert.equal(messages.children.length,2);
});

test('a direct send targets the chosen actor without secretary routing and clears only its successful draft',async()=>{
  const e=withContacts(environment());await openContacts(e);
  const input=e.nodes.get('direct-text');input.value='请问今天能见面吗？';await input.dispatch('input');
  assert.equal(e.nodes.get('direct-send').disabled,false);await e.nodes.get('direct-form').dispatch('submit');await flush();
  const call=e.calls.find(call=>call.url?.endsWith('/direct-message')),payload=JSON.parse(call.options.body);
  assert.deepEqual(Object.keys(payload).sort(),['actorId','requestId','text']);assert.equal(payload.actorId,'actor-npc');assert.equal(payload.text,'请问今天能见面吗？');
  assert.equal(input.value,'');assert.match(textOf(e.nodes.get('conversation-messages')),/请问今天能见面吗/);
  assert.ok(!e.calls.some(call=>call.url?.endsWith('/command')));
  assert.equal(e.nodes.get('direct-send').disabled,true);
});

test('contact switches preserve each draft and a failed send retains the message for retry',async()=>{
  const e=withContacts(environment());await openContacts(e);
  const input=e.nodes.get('direct-text');input.value='给乾哥的草稿';
  await contactRow(e,'actor-other').dispatch('click');input.value='给杨果的草稿';
  await contactRow(e,'actor-npc').dispatch('click');assert.equal(input.value,'给乾哥的草稿');
  e.fail();await e.nodes.get('direct-form').dispatch('submit');
  assert.equal(input.value,'给乾哥的草稿');assert.equal(e.nodes.get('direct-status').textContent,'network');assert.equal(e.nodes.get('direct-send').disabled,false);
  await contactRow(e,'actor-other').dispatch('click');assert.equal(input.value,'给杨果的草稿');
});

test('mobile opens the list, acknowledges only a visible thread and returns to the selected contact',async()=>{
  const e=withContacts(environment({mobile:true}));await openContacts(e);
  assert.equal(e.nodes.get('contacts-workspace').dataset.view,'list');
  assert.ok(!e.calls.some(call=>call.url?.includes('/conversation?')||call.url?.endsWith('/conversation/read')));
  await contactRow(e,'actor-npc').dispatch('click');await flush();
  assert.equal(e.nodes.get('contacts-workspace').dataset.view,'conversation');assert.equal(e.document.activeElement,e.nodes.get('conversation-name'));
  assert.equal(e.calls.filter(call=>call.url?.endsWith('/conversation/read')).length,1);
  await e.nodes.get('conversation-back').dispatch('click');assert.equal(e.nodes.get('contacts-workspace').dataset.view,'list');
  assert.equal(e.document.activeElement,contactRow(e,'actor-npc'));
  e.state.directThreads['actor-npc'].messages.push({id:3,fromActorId:'actor-npc',toActorId:'actor-player',text:'新的消息',createdAt:1792500000200});
  await e.timer.next();await e.timer.next();assert.equal(e.calls.filter(call=>call.url?.endsWith('/conversation/read')).length,1);
});

test('a reply refresh preserves the unsent draft and unchanged message nodes',async()=>{
  const e=withContacts(environment());await openContacts(e);const log=e.nodes.get('conversation-messages');
  const original=log.children[0],changes=log.replacements;e.nodes.get('direct-text').value='尚未发出的消息';
  await e.timer.next();await e.timer.next();assert.equal(log.replacements,changes);assert.equal(log.children[0],original);
  e.state.directThreads['actor-npc'].messages.push({id:3,fromActorId:'actor-npc',toActorId:'actor-player',text:'可以，下午见。',createdAt:1792500000200});
  await e.timer.next();await e.timer.next();await flush();assert.match(textOf(log),/可以，下午见/);assert.equal(e.nodes.get('direct-text').value,'尚未发出的消息');
});

test('switching contacts rejects a late response from the previous conversation',async()=>{
  const e=withContacts(environment({mobile:true}));await openContacts(e);
  let release;e.state.delayedThread={actorId:'actor-npc',promise:new Promise(resolve=>{release=resolve;})};
  const pending=contactRow(e,'actor-npc').dispatch('click');await flush();
  await contactRow(e,'actor-other').dispatch('click');assert.equal(e.nodes.get('conversation-name').textContent,'杨果');
  release();await pending;await flush();assert.equal(e.nodes.get('conversation-name').textContent,'杨果');assert.doesNotMatch(textOf(e.nodes.get('conversation-messages')),/养鸡场/);
});

test('pagination merges older messages without losing the latest conversation',async()=>{
  const e=withContacts(environment());e.state.directThreads['actor-npc'].hasMore=true;e.state.directThreads['actor-npc'].nextBefore=1;
  e.state.olderThread={contact:e.state.directContacts[0],messages:[{id:0,fromActorId:'actor-npc',toActorId:'actor-player',text:'早前的消息',createdAt:1792499999999}],hasMore:false,nextBefore:null,pending:false,error:''};
  await openContacts(e);assert.equal(e.nodes.get('conversation-older').hidden,false);
  await e.nodes.get('conversation-older').dispatch('click');assert.equal(e.nodes.get('conversation-older').hidden,true);
  const messages=e.nodes.get('conversation-messages').children;assert.deepEqual(messages.map(node=>node.dataset.messageId),[0,1,2]);
  assert.match(textOf(e.nodes.get('conversation-messages')),/早前的消息/);
  assert.ok(e.calls.some(call=>call.url?.includes('actorId=actor-npc&before=1')));
});

test('paused conversations stay readable and block direct sends until the game resumes',async()=>{
  const e=withContacts(environment());e.state.game.paused=true;e.state.game.status='paused';await openContacts(e);
  assert.equal(e.nodes.get('contacts-open').disabled,false);assert.match(textOf(e.nodes.get('conversation-messages')),/养鸡场/);
  e.nodes.get('direct-text').value='暂停期间的消息';await e.nodes.get('direct-form').dispatch('submit');
  assert.equal(e.nodes.get('direct-send').disabled,true);assert.equal(e.nodes.get('direct-status').textContent,'游戏已暂停');
  assert.ok(!e.calls.some(call=>call.url?.endsWith('/direct-message')));
  e.state.game.paused=false;e.state.game.status='running';await e.timer.next();assert.equal(e.nodes.get('direct-send').disabled,false);assert.equal(e.nodes.get('direct-text').value,'暂停期间的消息');
});

test('closing stops conversation polling and restores focus; ending clears private thread state',async()=>{
  const e=withContacts(environment());await openContacts(e);assert.equal(e.timer.jobs.size,2);
  e.nodes.get('direct-text').value='当前轮次的草稿';await e.nodes.get('contacts-close').dispatch('click');
  assert.equal(e.nodes.get('contacts-dialog').open,false);assert.equal(e.timer.jobs.size,1);assert.equal(e.document.activeElement,e.nodes.get('contacts-open'));
  await openContacts(e);e.state.game={started:false,sessionId:null};e.state.player=null;await e.timer.next();
  assert.equal(e.nodes.get('contacts-dialog').open,false);assert.equal(e.nodes.get('direct-text').value,'');assert.equal(e.nodes.get('contacts-open').disabled,true);
  assert.doesNotMatch(textOf(e.nodes.get('conversation-messages')),/养鸡场/);
});

test('Enter sends direct messages while Shift+Enter and composition remain available for text input',async()=>{
  const e=withContacts(environment());await openContacts(e);const input=e.nodes.get('direct-text');input.value='回车发送';await input.dispatch('input');
  await input.dispatch('keydown',{key:'Enter',shiftKey:true});await input.dispatch('keydown',{key:'Enter',isComposing:true});assert.ok(!e.calls.some(call=>call.url?.endsWith('/direct-message')));
  await input.dispatch('keydown',{key:'Enter'});await flush();assert.equal(e.calls.filter(call=>call.url?.endsWith('/direct-message')).length,1);
});

test('recoverable reply failures retry the existing message without resending text or disturbing the draft',async()=>{
  const e=withContacts(environment());const thread=e.state.directThreads['actor-npc'];thread.messages=thread.messages.slice(0,1);thread.error='消息回复暂时失败。';thread.retryMessageId=1;
  await openContacts(e);const retry=e.nodes.get('direct-retry'),input=e.nodes.get('direct-text');input.value='留待稍后发送的草稿';await input.dispatch('input');
  assert.equal(retry.hidden,false);assert.equal(retry.disabled,false);
  let release;e.state.delayedRetry=new Promise(resolve=>{release=resolve;});
  const operation=retry.dispatch('click');await flush();assert.equal(retry.disabled,true);assert.equal(e.nodes.get('direct-send').disabled,true);assert.equal(e.nodes.get('direct-status').textContent,'正在重试…');
  await retry.dispatch('click');assert.equal(e.calls.filter(call=>call.url?.endsWith('/conversation/retry')).length,1);
  release();await operation;await flush();
  const call=e.calls.find(call=>call.url?.endsWith('/conversation/retry')),payload=JSON.parse(call.options.body);
  assert.deepEqual(Object.keys(payload).sort(),['actorId','messageId','requestId']);assert.equal(payload.actorId,'actor-npc');assert.equal(payload.messageId,1);
  assert.ok(!e.calls.some(call=>call.url?.endsWith('/direct-message')));assert.equal(thread.messages.length,1);assert.equal(input.value,'留待稍后发送的草稿');
  assert.equal(retry.hidden,true);assert.equal(e.nodes.get('direct-status').textContent,'等待回复…');
});

test('reply retry stays unavailable for unsettled costs, paused games and pending work',async()=>{
  const e=withContacts(environment());const thread=e.state.directThreads['actor-npc'];thread.error='消息回复等待管理员处理。';thread.retryMessageId=null;
  await openContacts(e);const retry=e.nodes.get('direct-retry');assert.equal(retry.hidden,true);await retry.dispatch('click');
  thread.error='消息回复暂时失败。';thread.retryMessageId=1;thread.pending=true;await e.timer.next();await e.timer.next();assert.equal(retry.disabled,true);await retry.dispatch('click');
  thread.pending=false;e.state.game.paused=true;e.state.game.status='paused';await e.timer.next();await e.timer.next();assert.equal(retry.hidden,false);assert.equal(retry.disabled,true);await retry.dispatch('click');
  assert.ok(!e.calls.some(call=>call.url?.endsWith('/conversation/retry')));
});

test('retry failures retain the same request identity and cannot replace another contact',async()=>{
  const e=withContacts(environment());const thread=e.state.directThreads['actor-npc'];thread.messages=thread.messages.slice(0,1);thread.error='消息回复暂时失败。';thread.retryMessageId=1;
  await openContacts(e);e.nodes.get('direct-text').value='保留草稿';e.fail();await e.nodes.get('direct-retry').dispatch('click');assert.equal(e.nodes.get('direct-status').textContent,'network');assert.equal(e.nodes.get('direct-text').value,'保留草稿');
  let release;e.state.delayedRetry=new Promise(resolve=>{release=resolve;});const operation=e.nodes.get('direct-retry').dispatch('click');await flush();
  await contactRow(e,'actor-other').dispatch('click');e.nodes.get('direct-text').value='给杨果的草稿';release();await operation;
  const calls=e.calls.filter(call=>call.url?.endsWith('/conversation/retry'));assert.equal(calls.length,2);assert.equal(JSON.parse(calls[0].options.body).requestId,JSON.parse(calls[1].options.body).requestId);
  assert.equal(e.nodes.get('conversation-name').textContent,'杨果');assert.equal(e.nodes.get('direct-text').value,'给杨果的草稿');assert.equal(e.nodes.get('direct-status').textContent,'');
  assert.equal(e.nodes.get('direct-retry').hidden,true);
});

test('a late retry response cannot modify a new round with the same contact',async()=>{
  const e=withContacts(environment());e.state.game.sessionId='round-before-retry';const thread=e.state.directThreads['actor-npc'];thread.error='消息回复暂时失败。';thread.retryMessageId=1;
  await openContacts(e);let release;e.state.delayedRetry=new Promise(resolve=>{release=resolve;});const operation=e.nodes.get('direct-retry').dispatch('click');await flush();
  e.state.game.sessionId='round-after-retry';e.state.directThreads['actor-npc']={contact:e.state.directContacts[0],messages:[{id:100,fromActorId:'actor-npc',toActorId:'actor-player',text:'新一轮的对话',createdAt:1792500000400}],pending:false,error:'',retryMessageId:null,hasMore:false,nextBefore:null};
  await e.timer.next();await openContacts(e);e.nodes.get('direct-text').value='新一轮草稿';release();await operation;await flush();
  assert.equal(e.nodes.get('direct-text').value,'新一轮草稿');assert.equal(e.nodes.get('direct-status').textContent,'');assert.equal(e.nodes.get('direct-retry').hidden,true);
  assert.match(textOf(e.nodes.get('conversation-messages')),/新一轮的对话/);assert.doesNotMatch(textOf(e.nodes.get('conversation-messages')),/近况如何/);
});

test('the next round retains the persona but asks for confirmation before another command',async()=>{
  const e=environment();await flush();e.state.confirmSecretary=false;e.state.game.sessionId='personal-next-round';await e.timer.next();
  assert.equal(e.nodes.get('secretary-dialog').open,true);assert.equal(e.nodes.get('command-send').disabled,true);assert.equal(e.nodes.get('secretary-persona').value,e.state.secretary.prompt);
  await e.nodes.get('secretary-form').dispatch('submit');await flush();assert.equal(e.nodes.get('secretary-dialog').open,false);assert.equal(e.nodes.get('command-send').disabled,false);assert.equal(e.state.secretary.confirmedSessionId,'personal-next-round');
});

test('current real activity is visible before task classification and excludes another actor',async()=>{
  const e=environment();e.state.secretaryActivity=[{actorId:'actor-other',state:'running',text:'外人的私事',phase:'secretary'},{actorId:'actor-player',state:'running',text:'请校长安排学生宣传',phase:'npc_consult',progressMessage:'正在与百合女校校长商量'}];await flush();
  assert.equal(e.nodes.get('secretary-activity').hidden,false);assert.match(e.nodes.get('secretary-activity-title').textContent,/百合女校/);assert.doesNotMatch(e.nodes.get('secretary-activity-detail').textContent,/外人/);
  e.state.secretaryActivity=[];await e.timer.next();assert.equal(e.nodes.get('secretary-activity').hidden,true);
});

test('editing the secretary preserves the unsent command and leaves direct messaging separate',async()=>{
  const e=environment();await flush();e.nodes.get('command-text').value='等会发送的委托';await e.nodes.get('secretary-settings').dispatch('click');
  e.nodes.get('secretary-persona').value='你叫阿青，用很简短的口吻称呼我先生。';await e.nodes.get('secretary-form').dispatch('submit');await flush();
  assert.equal(e.state.secretary.prompt,'你叫阿青，用很简短的口吻称呼我先生。');assert.equal(e.nodes.get('command-text').value,'等会发送的委托');assert.ok(!e.calls.some(call=>call.url.endsWith('/command')||call.url.endsWith('/direct-message')));
});

(async()=>{for(const [name,run] of tests){await run();checks++;process.stdout.write(`PASS ${name}\n`);}process.stdout.write(`${checks} game frontend checks passed.\n`);})().catch(error=>{console.error(error);process.exitCode=1;});
