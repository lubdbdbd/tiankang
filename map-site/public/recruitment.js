import {createRequestId} from './request-id.js';

export function createRecruitment({document, container, placeId}) {
  const host=document.defaultView, abort=new AbortController();
  let viewVersion=0, lastRead=0, disposed=false, timer=0, loading=false, hall=null, selected=null, signature='', conversationSignature='', pending=false, sending=false, retryId=null, olderBefore=null, messages=new Map(), sendKey=null;
  const make=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;};
  const button=(text,fn,cls='recruitment-button')=>{const b=make('button',cls,text);b.type='button';b.onclick=fn;return b;};
  const root=make('div','recruitment'), notice=make('p','recruitment-notice');notice.setAttribute('role','status');notice.hidden=true;
  const list=make('div','recruitment-list'), conversation=make('div','recruitment-conversation');conversation.hidden=true;
  root.append(notice,list,conversation);container.replaceChildren(root);container.dataset.recruitment='';
  if(!document.querySelector('link[data-recruitment-style]')){const s=make('link');s.rel='stylesheet';s.href='/recruitment.css';s.dataset.recruitmentStyle='';document.head.append(s);}
  const error=message=>{notice.textContent=message;notice.hidden=!message;};
  async function api(path,payload) {
    const response=await fetch('/api/game/'+path,{credentials:'same-origin',cache:'no-store',signal:abort.signal,
      ...(payload?{method:'POST',headers:{'Content-Type':'application/json','X-Tiankang-Request':'1'},body:JSON.stringify({requestId:createRequestId(),...payload})}:{})});
    const result=await response.json();
    if(!response.ok)throw Object.assign(new Error(result.error || '读取失败，请重试。'),{status:response.status});
    if(disposed)throw new DOMException('Closed','AbortError');
    return result;
  }
  function portrait(person,cls='recruitment-portrait') {
    const frame=make('span',cls);
    if(person.portraitUrl&&/^\/(?!\/)/.test(person.portraitUrl)){const photo=make('img');photo.src=person.portraitUrl;photo.alt=person.name+'的照片';photo.loading='lazy';photo.onerror=()=>{photo.remove();frame.textContent=person.name.slice(0,1);};frame.append(photo);}
    else frame.textContent=person.name.slice(0,1);
    return frame;
  }
  function renderHall() {
    const next=JSON.stringify(hall);if(next===signature)return;signature=next;
    const focusId=document.activeElement?.dataset.candidate;
    const heading=make('div','recruitment-heading');heading.append(make('h3','','待招募'));
    if(placeId==='tk-012')heading.append(make('span','recruitment-scene','一层 · 高级酒吧'));
    list.replaceChildren(heading);
    if(!hall?.playing){const state=make('div','recruitment-empty');state.append(make('p','',hall?.started?'请先选择在玩角色':'游戏尚未开始'));const link=make('a','recruitment-button','角色系统');link.href='/characters.html';state.append(link);list.append(state);return;}
    const grid=make('div','recruitment-grid');list.append(grid);
    for(let index=0;index<4;index++){
      const slot=hall.slots.find(s=>s.slot===index), person=slot?.candidate, card=make('article','recruitment-card');card.dataset.slot=String(index);
      if(person){
        card.dataset.actor=person.id;const head=make('div','recruitment-card-heading'), words=make('div','recruitment-card-name');
        words.append(make('h4','',person.name),make('span','recruitment-title',person.title));head.append(portrait(person),words);card.append(head);
        if(person.background)card.append(make('p','recruitment-background',person.background));
        if(person.skills?.length){const skills=make('ul','recruitment-skills');for(const skill of person.skills.slice(0,1))skills.append(make('li','',skill));card.append(skills);}
        if(person.aspiration)card.append(make('p','recruitment-aspiration',person.aspiration));
        const talk=button('对话',()=>void openConversation(person));talk.dataset.candidate=person.id;talk.setAttribute('aria-label','与'+person.name+'对话');card.append(talk);
      }else{
        card.classList.add('recruitment-waiting');card.setAttribute('aria-busy',String(slot?.state!=='failed'));
        card.append(make('span','recruitment-slot',String(index+1).padStart(2,'0')),make('p','',slot?.state==='failed'?'人物暂未到场':'正在等候来客…'));
        if(slot?.state==='failed')card.append(button('重试',()=>void visit(),'recruitment-link'));
      }
      grid.append(card);
    }
    if(hall.recruited.length){const recruited=make('section','recruitment-recruited');recruited.append(make('h3','','已招募'));for(const person of hall.recruited){const row=button(person.name,()=>void openConversation(person),'recruitment-recruited-person');row.prepend(portrait(person,'recruitment-small-portrait'));row.setAttribute('aria-label','与'+person.name+'对话');recruited.append(row);}list.append(recruited);}
    if(focusId&&!selected)list.querySelector('[data-candidate="'+CSS.escape(focusId)+'"]')?.focus({preventScroll:true});
  }
  const conversationHead=make('div','recruitment-conversation-heading'), back=button('返回',()=>leaveConversation(),'recruitment-link'), name=make('h3'), avatar=make('span');
  conversationHead.append(back,avatar,name);const history=make('div','recruitment-history');history.setAttribute('aria-label','对话记录');history.setAttribute('role','log');
  const older=button('更早消息',()=>void loadOlder(),'recruitment-link');older.hidden=true;
  const profile=make('details','recruitment-profile'), summary=make('summary','','人物资料'), profileBody=make('div');profile.append(summary,profileBody);history.append(profile);
  const stream=make('div','recruitment-messages'), state=make('p','recruitment-dialogue-state');state.setAttribute('role','status');
  const retry=button('重试',()=>void retryMessage(),'recruitment-link');retry.hidden=true;history.append(older,stream,state,retry);
  const form=make('form','recruitment-compose'), label=make('label','recruitment-input-label','对话'), text=make('textarea'), send=make('button','recruitment-button','发送');
  text.maxLength=4000;text.rows=3;text.placeholder='说点什么…';text.id='recruitment-text';label.htmlFor=text.id;send.type='submit';send.disabled=true;form.append(label,text,send);conversation.append(conversationHead,history,form);
  const updateSend=()=>{send.disabled=!selected||!text.value.trim()||sending||pending||hall?.paused;send.textContent=sending?'发送中…':'发送';text.disabled=Boolean(sending||hall?.paused);};
  text.addEventListener('input',updateSend);
  text.addEventListener('keydown',event=>{if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)){event.preventDefault();if(!send.disabled)form.requestSubmit();}});
  function leaveConversation(){viewVersion++;lastRead=0;const id=selected?.id;selected=null;conversation.hidden=true;list.hidden=false;error('');text.value='';sendKey=null;list.querySelector('[data-candidate="'+CSS.escape(id||'')+'"]')?.focus();}
  async function openConversation(person){viewVersion++;lastRead=0;selected=person;messages=new Map();conversationSignature='';olderBefore=null;conversation.hidden=false;list.hidden=true;text.value='';sendKey=null;avatar.replaceChildren(portrait(person,'recruitment-small-portrait'));name.textContent=person.name;profile.open=false;profileBody.replaceChildren(...[person.title,person.background,...(person.skills||[]),person.aspiration].filter(Boolean).map(value=>make('p','',value)));error('');stream.replaceChildren(make('p','recruitment-empty','正在读取…'));await loadConversation();if(!disposed&&selected?.id===person.id)text.focus({preventScroll:true});}
  function renderConversation(result,append=false){
    pending=result.pending;retryId=result.retryMessageId;olderBefore=append?result.nextBefore:olderBefore||result.nextBefore;older.hidden=!olderBefore;retry.hidden=!retryId;
    state.textContent=hall?.paused?'游戏已暂停':result.error||(pending?'正在回复…':'');
    const bottom=history.scrollHeight-history.scrollTop-history.clientHeight<65, prior=history.scrollHeight, top=history.scrollTop;
    for(const item of result.messages)messages.set(item.id,item);
    const rows=[...messages.values()].sort((a,b)=>a.id-b.id), next=JSON.stringify(rows);
    if(next!==conversationSignature){conversationSignature=next;stream.replaceChildren(...rows.map(item=>{const bubble=make('div','recruitment-message'+(item.isOwn?' is-own':''));bubble.dataset.messageId=String(item.id);bubble.append(make('small','',item.isOwn?'我':selected.name),make('p','',item.text));return bubble;}));if(!rows.length)stream.append(make('p','recruitment-empty','暂无消息'));if(append)history.scrollTop=top+history.scrollHeight-prior;else if(bottom||rows.length<3)history.scrollTop=history.scrollHeight;}
    updateSend();
    const last=rows.at(-1);if(last&&!append&&last.id>lastRead){lastRead=last.id;void api('conversation/read',{actorId:selected.id,messageId:last.id}).catch(()=>{});}
  }
  async function loadConversation(){if(!selected||disposed)return;const id=selected.id,version=viewVersion;try{const result=await api('conversation?actorId='+encodeURIComponent(id));if(selected?.id===id&&version===viewVersion)renderConversation(result);}catch(e){if(e.name!=='AbortError'&&selected?.id===id)error(e.status===404?'此人已离开待招募名单。':e.message);}}
  async function loadOlder(){const id=selected?.id,cursor=olderBefore;if(!id||!cursor)return;older.disabled=true;try{const result=await api('conversation?actorId='+encodeURIComponent(id)+'&before='+cursor);if(selected?.id===id){olderBefore=result.nextBefore;renderConversation(result,true);}}catch(e){if(e.name!=='AbortError')error(e.message);}finally{older.disabled=false;}}
  async function retryMessage(){if(!selected||!retryId)return;retry.disabled=true;try{await api('conversation/retry',{actorId:selected.id,messageId:retryId});await loadConversation();}catch(e){if(e.name!=='AbortError')error(e.message);}finally{retry.disabled=false;}}
  form.onsubmit=async event=>{event.preventDefault();if(send.disabled)return;const id=selected.id,body=text.value.trim();if(!sendKey||sendKey.text!==body||sendKey.actorId!==id)sendKey={requestId:createRequestId(),text:body,actorId:id};sending=true;error('');updateSend();try{await api('direct-message',sendKey);if(selected?.id===id){text.value='';sendKey=null;await loadConversation();}}catch(e){if(e.name!=='AbortError')error(e.message);}finally{sending=false;updateSend();}};
  async function visit(){try{hall=await api('recruitment/visit',{placeId});renderHall();error('');}catch(e){if(e.name!=='AbortError')error(e.message);}}
  async function refresh(initial=false){
    if(loading||disposed)return;loading=true;
    try{const next=await api('recruitment?placeId='+encodeURIComponent(placeId)),entered=!hall?.playing||hall.sessionId!==next.sessionId||hall.playerId!==next.playerId;if(hall&&(hall.sessionId!==next.sessionId||hall.playerId!==next.playerId)){leaveConversation();messages.clear();}hall=next;renderHall();if(hall.playing&&!hall.paused&&(initial||entered||hall.slots.length<4))await visit();if(selected)await loadConversation();}
    catch(e){if(e.name!=='AbortError'){error(e.status===401?'请登录后查看':e.message);if(e.status===401){const link=make('a','recruitment-button','登录');link.href='/login.html';list.replaceChildren(link);}}}
    finally{loading=false;if(!disposed){host.clearTimeout(timer);timer=host.setTimeout(()=>{if(document.visibilityState==='hidden'){schedule();return;}void refresh();},2500);}}
  }
  function schedule(){host.clearTimeout(timer);if(!disposed)timer=host.setTimeout(()=>void refresh(),5000);}
  void refresh(true);
  return {refresh:()=>void refresh(),dispose(){disposed=true;host.clearTimeout(timer);abort.abort();delete container.dataset.recruitment;}};
}
