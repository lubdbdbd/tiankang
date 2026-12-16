import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {JSDOM} from 'jsdom';
import {CHAT_URL,GAME_ORIGIN,gameOrigin,validJob,messageKey} from '../protocol.js';

const id='portrait-'+('a'.repeat(32));
const job={id,actorId:'npc-one',actorName:'修伞匠',prompt:'任务编号：'+id+'\n成年虚构人物黑白照。',
  lease:'f'.repeat(32),sourceHash:'b'.repeat(64),chatUrl:CHAT_URL,stage:'claimed'};
const fixture=(await readFile(new URL('../../map-site/qa/chat-image-routing-20261026/chat-region-fixture.html',import.meta.url),'utf8'))
  .replaceAll('tiankang-chat-portrait-acceptance-20261026',id);
const content=await readFile(new URL('../chat-content.js',import.meta.url),'utf8');
function adapter(html=fixture,url=CHAT_URL){
  const dom=new JSDOM(html,{url,runScripts:'outside-only'});let handler;
  dom.window.chrome={runtime:{id:'test-connector',onMessage:{addListener(value){handler=value;}}}};
  dom.window.Element.prototype.getClientRects=function(){return this.hidden?[]:[{width:100,height:30}];};
  for(const [name,value] of Object.entries({naturalWidth:600,naturalHeight:800,complete:true}))
    Object.defineProperty(dom.window.HTMLImageElement.prototype,name,{configurable:true,get(){return value;}});
  dom.window.eval(content);
  const call=(action,extra={})=>new Promise(resolve=>handler({target:'tiankang-chat',action,jobId:id,...extra},{id:'test-connector'},resolve));
  return {dom,call};
}
test('real rendered conversation associates the exact task with its own generated image',async()=>{
  const a=adapter();try{assert.deepEqual({...await a.call('inspect')},{state:'ready',found:true});
    assert.deepEqual({...await a.call('inspect',{jobId:'portrait-'+('c'.repeat(32))})},{state:'idle',found:false});
  }finally{a.dom.window.close();}
});
test('an already submitted message is never submitted a second time',async()=>{
  const a=adapter();try{const result=await a.call('submit',{job});assert.equal(result.state,'ready');assert.equal(result.found,true);}
  finally{a.dom.window.close();}
});
test('a fresh task can fill a background editable without execCommand support',async()=>{
  const fresh={...job,id:'portrait-'+('e'.repeat(32))};fresh.prompt='任务编号：'+fresh.id+'\n独立人物 <img src=x>，只作为文字。';
  const a=adapter();let clicks=0;
  try{const doc=a.dom.window.document;doc.execCommand=()=>false;
    const send=doc.createElement('button');send.setAttribute('aria-label','发送');send.onclick=()=>clicks++;doc.body.append(send);
    const result=await a.call('submit',{job:fresh,jobId:fresh.id});
    assert.equal(result.state,'submitted');assert.equal(clicks,1);
    const editor=doc.querySelector('[aria-label="询问 ChatGPT"]');assert.equal(editor.querySelector('img'),null);
    assert.ok(editor.textContent.includes(fresh.id));
  }finally{a.dom.window.close();}
});
test('a different conversation is rejected before reading or writing messages',async()=>{
  const a=adapter(fixture,'https://chatgpt.com/c/another-conversation');
  try{assert.equal((await a.call('inspect')).state,'conversation');}finally{a.dom.window.close();}
});
test('the task marker in another turn cannot borrow its image',async()=>{
  const html=fixture.replaceAll(id,'portrait-'+('d'.repeat(32)));
  const a=adapter(html);try{assert.equal((await a.call('inspect')).found,false);}finally{a.dom.window.close();}
});
test('duplicate task messages stop automatic processing',async()=>{
  const a=adapter();try{
    const turn=a.dom.window.document.querySelector('[data-talvt-turn-state]');turn.parentElement.append(turn.cloneNode(true));
    assert.equal((await a.call('inspect')).state,'interface');
  }finally{a.dom.window.close();}
});
test('multiple images in one task stop automatic matching',async()=>{
  const a=adapter();try{const image=a.dom.window.document.querySelector('[data-testid="generated-image-gallery"] img');image.parentElement.append(image.cloneNode());
    assert.equal((await a.call('inspect')).error,'multiple_images');
  }finally{a.dom.window.close();}
});
test('picture bytes come only from the matched rendered asset',async()=>{
  const a=adapter();let fetched;
  try{a.dom.window.fetch=async url=>{fetched=url;return {ok:true,blob:async()=>new a.dom.window.Blob([new Uint8Array([1,2,3])],{type:'image/png'})};};
    const result=await a.call('image');assert.equal(result.state,'ready');assert.match(result.photo,/^data:image\/png;base64,/);
    assert.ok(fetched.startsWith('blob:https://chatgpt.com/'));
  }finally{a.dom.window.close();}
});
test('unrelated asset addresses never trigger an arbitrary download',async()=>{
  const a=adapter();try{a.dom.window.document.querySelector('[data-testid="generated-image-gallery"] img').src='https://example.invalid/private';
    a.dom.window.fetch=()=>{throw Error('must not fetch');};assert.equal((await a.call('image')).state,'download');
  }finally{a.dom.window.close();}
});
test('one task cannot change the fixed chat, lease, or supported game host',()=>{
  assert.equal(validJob(job),true);assert.equal(Boolean(validJob({...job,chatUrl:'https://chatgpt.com/'})),false);
  assert.equal(Boolean(validJob({...job,lease:'wrong'})),false);assert.equal(gameOrigin(GAME_ORIGIN+'/'),GAME_ORIGIN);
  assert.equal(gameOrigin('http://127.0.0.1:8769/'),'http://127.0.0.1:8769');
  for(const url of ['https://example.com/','http://127.0.0.1:51515/','http://user:password@127.0.0.1:8769/','http://127.0.0.1:8769/private'])assert.throws(()=>gameOrigin(url));
  assert.notEqual(messageKey(job),messageKey({...job,id:'portrait-'+('c'.repeat(32))}));
});

let moduleIndex=0;
async function background(config={},scenario={}){
  const state={enabled:true,origin:GAME_ORIGIN,clientId:'test-browser-'+('a'.repeat(32)),...config};
  const actions=[];const events={addListener(){}};
  globalThis.chrome={storage:{local:{async get(){return {...state};},async set(value){Object.assign(state,value);}}},
    alarms:{create:async()=>{},onAlarm:events},runtime:{id:'test-connector',onInstalled:events,onStartup:events,onMessage:events},
    tabs:{onUpdated:events,async create(value){actions.push({create:value});return {id:2,url:value.url};},
      async query({url}){const tabs=url.startsWith('https://chatgpt.com')?[{id:2,url:CHAT_URL},...(scenario.duplicateLiveChat?[{id:3,url:CHAT_URL}]:[])]:[{id:1,url:GAME_ORIGIN+'/'}];return scenario.staleTabs?[{id:99,url:tabs[0].url},...tabs]:tabs;},
      async sendMessage(_id,message){actions.push({...message,tabId:_id});if(_id===99)throw Error('No receiving content script');
        if(message.target==='tiankang-game'){
          if(message.path==='/poll')return {ok:true,data:{job:scenario.noJob?null:job}};
          if(message.path==='/complete'&&scenario.lostReply)return {ok:false,error:'response lost'};
          return {ok:true,data:{ready:true,accepted:true}};
        }
        if(message.action==='inspect')return scenario.view||{state:'idle',found:false};
        if(message.action==='submit'){if(scenario.lostSubmitReply)throw Error('Submit reply lost');return {state:'submitted'};}
        if(message.action==='image')return {state:'ready',photo:'data:image/png;base64,AQID'};
      }}};
  const module=await import('../background.js?case='+moduleIndex++);
  return {state,actions,tick:module.tick};
}
test('durable outbox records the task before one browser submission',async()=>{
  const b=await background();await b.tick();assert.equal(b.state.pending.id,id);assert.equal(b.state.prepared,id);
  assert.equal(b.actions.filter(a=>a.action==='submit').length,1);
  assert.equal(b.actions.filter(a=>a.path==='/complete').length,0);
});
test('restart reconciles the existing reply and uploads without generating again',async()=>{
  const b=await background({pending:job,prepared:id},{view:{state:'ready',found:true}});await b.tick();
  assert.equal(b.actions.filter(a=>a.action==='submit').length,0);assert.equal(b.actions.filter(a=>a.path==='/complete').length,1);
  assert.equal(b.state.pending,null);assert.equal(b.state.prepared,null);
});
test('an ambiguous interrupted send pauses instead of repeating the request',async()=>{
  const b=await background({pending:job,prepared:id});await b.tick();assert.equal(b.state.enabled,false);
  assert.equal(b.actions.filter(a=>a.action==='submit').length,0);
});
test('a lost upload reply keeps the source image available and does not regenerate',async()=>{
  const b=await background({pending:job,prepared:id},{view:{state:'ready',found:true},lostReply:true});await b.tick();
  assert.equal(b.state.pending.id,id);assert.equal(b.actions.filter(a=>a.action==='submit').length,0);
});
test('retired or absent jobs clear the local pointer without another generation',async()=>{
  const b=await background({pending:job,prepared:id},{noJob:true,view:{state:'ready',found:true}});await b.tick();
  assert.equal(b.state.pending,null);assert.equal(b.actions.filter(a=>a.action==='submit').length,0);
});

test('old duplicate tabs cannot hide an available game or fixed-chat connection',async()=>{
  const b=await background({pending:job,prepared:id},{staleTabs:true,view:{state:'ready',found:true}});await b.tick();
  assert.equal(b.state.pending,null);assert.equal(b.actions.filter(a=>a.action==='submit').length,0);
  assert.equal(b.actions.filter(a=>a.path==='/complete'&&a.tabId===1).length,1);
  assert.equal(b.state.error,'');
});

test('an ambiguous submission never retries in a second live chat tab',async()=>{
  const b=await background({},{staleTabs:true,duplicateLiveChat:true,lostSubmitReply:true});await b.tick();
  assert.equal(b.actions.filter(a=>a.action==='submit').length,1);assert.equal(b.state.prepared,id);
  await b.tick();assert.equal(b.state.enabled,false);assert.equal(b.actions.filter(a=>a.action==='submit').length,1);
});
