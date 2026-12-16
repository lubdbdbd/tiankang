import {CHAT_URL,GAME_ORIGIN,LOCAL_ORIGIN,gameOrigin,validJob,messageKey,binding} from './protocol.js';
let running=false;
const local=()=>chrome.storage.local.get(['enabled','origin','clientId','pending','prepared','status','error']);
async function tabsFor(url){
  const tabs=await chrome.tabs.query({url:url.startsWith('https://chatgpt.com')?'https://chatgpt.com/*':new URL(url).origin+'/*'});
  return tabs.filter(tab=>tab.url?.split(/[?#]/)[0]===url || url===new URL(url).origin && tab.url?.startsWith(url+'/'));
}
async function game(origin,path,payload){
  const tabs=await tabsFor(origin);if(!tabs.length){await chrome.tabs.create({url:origin+'/',active:false});throw Error('正在连接天康站点，请保持陆白账号登录。');}
  for(const tab of tabs){
    let result;try{result=await chrome.tabs.sendMessage(tab.id,{target:'tiankang-game',path,method:payload?'POST':'GET',payload});}catch{continue;}
    if(!result)continue;
    if(!result.ok)throw Error(result.error||'天康站点暂未连接。');return result.data;
  }
  throw Error('请刷新天康页面以连接生图。');
}
async function chat(action,job){
  const tabs=await tabsFor(CHAT_URL);if(!tabs.length){await chrome.tabs.create({url:CHAT_URL,active:false});return {state:'loading'};}
  for(const tab of tabs){
    if(action==='submit'){
      try{if(!await chrome.tabs.sendMessage(tab.id,{target:'tiankang-chat',action:'inspect',jobId:job?.id,job}))continue;}catch{continue;}
      // A lost submit reply is ambiguous: never try a second tab.
      try{return await chrome.tabs.sendMessage(tab.id,{target:'tiankang-chat',action,jobId:job?.id,job})||{state:'loading'};}catch{return {state:'loading'};}
    }
    try{const result=await chrome.tabs.sendMessage(tab.id,{target:'tiankang-chat',action,jobId:job?.id,job});if(result)return result;}catch{}
  }
  return {state:'loading'};
}
async function update(value){await chrome.storage.local.set(value);}
export async function tick(){
  if(running)return;running=true;
  try{
    const config=await local();if(!config.enabled)return;
    const origin=gameOrigin(config.origin||GAME_ORIGIN);
    const clientId=config.clientId||crypto.randomUUID().replaceAll('-','');
    if(!config.clientId)await update({clientId});
    const page=await chat('inspect',config.pending);
    const poll=await game(origin,'/poll',{clientId,chatUrl:CHAT_URL,canClaim:!config.pending&&page.state==='idle'});
    if(poll.retiredJobId){await update({pending:null,prepared:null,status:'等待任务',error:''});return;}
    const job=poll.job;
    if(!job){await update({pending:null,prepared:null,status:poll.paused?'游戏已暂停':'等待任务',error:''});return;}
    if(!validJob(job))throw Error('生图任务格式无效。');
    if(config.pending&&config.pending.id!==job.id)throw Error('原生图任务需要先恢复。');
    await update({pending:job,status:'正在生成：'+job.actorName,error:''});
    let view=await chat('inspect',job);
    if(job.retiredActor&&!view.found&&view.state==='idle'){
      await game(origin,'/error',{...binding(job,clientId),code:'cancelled'});
      await update({pending:null,prepared:null,status:'等待任务',error:''});return;
    }
    if(['login','captcha','quota','conversation','interface','refused'].includes(view.state)){
      await game(origin,'/error',{...binding(job,clientId),code:view.state});
      await update({enabled:false,error:view.state==='refused'?'本次图片未生成，请查看固定对话。':'请检查 ChatGPT 固定对话后继续连接。'});return;
    }
    if(!view.found&&view.state==='idle'){
      // Store before clicking. A restart reconciles the marker instead of sending again.
      if(config.prepared===job.id){await update({enabled:false,error:'发送记录需要核对，请查看固定对话。'});return;}
      if(job.stage==='sent'){await update({enabled:false,error:'原生图消息尚未加载，请打开固定对话后继续。'});return;}
      await update({prepared:job.id});
      view=await chat('submit',job);
      if(view.state!=='submitted'&&!view.found)throw Error('生图消息尚未发出，请检查固定对话。');
      return;
    }
    if(view.found){
      const messageId=messageKey(job);
      await game(origin,'/sent',{...binding(job,clientId),messageId});
      if(view.state==='ready'){
        const image=await chat('image',job);
        if(image.state!=='ready'){await game(origin,'/error',{...binding(job,clientId),code:'download'});return;}
        const saved=await game(origin,'/complete',{...binding(job,clientId),messageId,photo:image.photo});
        if(saved.ready||saved.retired)await update({pending:null,prepared:null,status:'等待任务',error:''});
      }
    }
  }catch(error){await update({error:String(error.message||'浏览器连接暂时中断。').slice(0,200)});}
  finally{running=false;}
}
chrome.runtime.onInstalled.addListener(async()=>{const c=await local();await update({enabled:c.enabled||false,origin:c.origin||GAME_ORIGIN,status:'未连接'});await chrome.alarms.create('tiankang-images',{periodInMinutes:.5});});
chrome.runtime.onStartup.addListener(async()=>{await chrome.alarms.create('tiankang-images',{periodInMinutes:.5});await tick();});
chrome.alarms.onAlarm.addListener(a=>{if(a.name==='tiankang-images')void tick();});
chrome.tabs.onUpdated.addListener((_id,info,tab)=>{if(info.status==='complete'&&[CHAT_URL,GAME_ORIGIN,LOCAL_ORIGIN].some(url=>tab.url?.startsWith(url)))void tick();});
chrome.runtime.onMessage.addListener((message,sender,reply)=>{
  if(sender.id!==chrome.runtime.id||message?.target!=='tiankang-control')return;
  (async()=>{try{
    if(sender.tab){
      const origin=gameOrigin(new URL(sender.tab.url).origin);
      if(message.origin!==origin||!['start','pause','status','confirm-not-sent'].includes(message.action))throw Error('连接请求无效。');
    }
    if(message.action==='start'){const origin=gameOrigin(message.origin||GAME_ORIGIN);await update({origin,enabled:true,error:''});await tick();}
    else if(message.action==='pause'){
      const c=await local();if(c.clientId)try{await game(c.origin||GAME_ORIGIN,'/error',{clientId:c.clientId,chatUrl:CHAT_URL,jobId:null,lease:null,code:'paused'});}catch{}
      await update({enabled:false,status:'已暂停'});
    }
    else if(message.action==='confirm-not-sent'){
      const c=await local();if(c.pending){
        const page=await chat('inspect',c.pending);
        if(!page.found&&(page.state!=='idle'||c.pending.stage==='sent'))throw Error('原生图消息需要先恢复。');
      }
      await update({prepared:null,enabled:true,error:''});await tick();
    }
    else if(message.action==='open')await chrome.tabs.create({url:CHAT_URL});
    const state=await local();
    reply(sender.tab?{ok:true,enabled:state.enabled,status:state.status,error:state.error,origin:state.origin,version:chrome.runtime.getManifest().version}:{ok:true,...state});
  }catch(e){reply({ok:false,error:e.message});}})();return true;
});
