(() => {
  const fixed='https://chatgpt.com/c/00000000-0000-4000-8000-000000000000';
  const visible=el=>el && el.getClientRects().length>0;
  const buttons=()=>[...document.querySelectorAll('button')].filter(visible);
  const named=(el,names)=>names.includes((el.getAttribute('aria-label')||el.textContent||'').trim());
  const region=()=>[...document.querySelectorAll('[role="region"]')].find(el=>['对话','Conversation'].includes(el.getAttribute('aria-label')));
  function editor(){return [...document.querySelectorAll('[role="textbox"],[contenteditable="true"],textarea')].find(el=>visible(el)&&['询问 ChatGPT','Ask ChatGPT','Message ChatGPT'].includes(el.getAttribute('aria-label')||el.getAttribute('placeholder')));}
  function inspect(jobId){
    if(location.origin+location.pathname!==fixed) return {state:'conversation'};
    if(document.querySelector('iframe[src*="challenges.cloudflare.com"]') || /verify you are human|验证您是真人/i.test(document.title)) return {state:'captcha'};
    if(!editor()) return {state:buttons().some(b=>named(b,['登录','Log in']))?'login':'interface'};
    const busy=buttons().some(b=>named(b,['停止','Stop','Stop generating']));
    const root=region(); if(!root) return {state:busy?'busy':'idle',found:false};
    const marker='任务编号：'+jobId;
    const turns=[...root.querySelectorAll('[data-talvt-turn-state]')];
    const matches=jobId?turns.filter(turn=>[...turn.querySelectorAll('h4')].some(h=>/^(你说|You said)/.test(h.textContent.trim())&&h.parentElement.textContent.includes(marker))):[];
    if(matches.length>1) return {state:'interface',error:'duplicate_message'};
    const turn=matches[0];
    if(!turn) return {state:busy?'busy':'idle',found:false};
    const images=[...turn.querySelectorAll('[data-testid="generated-image-gallery"] img')].filter(img=>img.complete && img.naturalWidth>=256 && img.naturalHeight>=256);
    if(images.length===1 && turn.getAttribute('data-talvt-turn-state')==='complete') return {state:'ready',found:true};
    if(images.length>1) return {state:'interface',found:true,error:'multiple_images'};
    const complete=turn.getAttribute('data-talvt-turn-state')==='complete';
    const text=turn.textContent||'';
    if(complete&&!busy&&/达到.{0,10}(限制|上限)|image generation limit|try again later|稍后重试/i.test(text)) return {state:'quota',found:true};
    if(complete&&!busy&&/无法.{0,12}(生成|创建)|不能.{0,12}(图片|图像)|can.t.{0,20}(generate|create)|unable to generate/i.test(text)) return {state:'refused',found:true};
    return {state:'busy',found:true};
  }
  async function submit(job){
    const state=inspect(job.id); if(state.found) return state;
    if(state.state!=='idle') return state;
    const input=editor();
    if((input.value||input.textContent||'').trim() && !/^(询问 ChatGPT|Ask ChatGPT)$/.test((input.value||input.textContent||'').trim())) return {state:'interface',error:'composer_not_empty'};
    input.focus();
    if(input.tagName==='TEXTAREA'){
      const setter=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;setter.call(input,job.prompt);
      input.dispatchEvent(new Event('input',{bubbles:true}));
    }else{
      const range=document.createRange();range.selectNodeContents(input);const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
      const inserted=typeof document.execCommand==='function'&&document.execCommand('insertText',false,job.prompt);
      if(!inserted||!input.textContent.includes(job.id)){
        const fragment=document.createDocumentFragment();
        for(const line of job.prompt.split('\n')){const paragraph=document.createElement('p');if(line)paragraph.textContent=line;else paragraph.append(document.createElement('br'));fragment.append(paragraph);}
        input.replaceChildren(fragment);
        input.dispatchEvent(new InputEvent('input',{bubbles:true,composed:true,inputType:'insertText',data:job.prompt}));
      }
    }
    let send;
    for(let attempt=0;attempt<30;attempt++){
      await new Promise(resolve=>setTimeout(resolve,100));
      send=buttons().find(b=>named(b,['发送','Send','Send prompt'])&&!b.disabled);
      if(send)break;
    }
    if(!send) return {state:'interface'};
    send.click(); return {state:'submitted'};
  }
  async function image(jobId){
    if(inspect(jobId).state!=='ready') return {state:'busy'};
    const turn=[...region().querySelectorAll('[data-talvt-turn-state]')].find(t=>[...t.querySelectorAll('h4')].some(h=>/^(你说|You said)/.test(h.textContent.trim())&&h.parentElement.textContent.includes('任务编号：'+jobId)));
    const img=turn.querySelector('[data-testid="generated-image-gallery"] img');
    const url=new URL(img.currentSrc||img.src,location.href);
    if(url.protocol!=='blob:'&&!(url.protocol==='https:'&&(url.hostname==='chatgpt.com'||url.hostname.endsWith('.oaiusercontent.com')))) return {state:'download'};
    try{
      const response=await fetch(url.href,{credentials:'same-origin'}); if(!response.ok) return {state:'download'};
      const blob=await response.blob();if(!['image/png','image/jpeg','image/webp'].includes(blob.type)||blob.size>8*1024*1024)return {state:'download'};
      const data=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(blob);});
      return {state:'ready',photo:data};
    }catch{return {state:'download'};}
  }
  chrome.runtime.onMessage.addListener((message,sender,reply)=>{
    if(sender.id!==chrome.runtime.id || message?.target!=='tiankang-chat')return;
    if(message.jobId&&!/^portrait-[a-f0-9]{32}$/.test(message.jobId)){reply({state:'interface'});return;}
    (async()=>{try{
      if(message.action==='inspect')reply(inspect(message.jobId));
      else if(message.action==='submit'&&message.job?.id===message.jobId&&typeof message.job.prompt==='string'&&message.job.prompt.length<20000)reply(await submit(message.job));
      else if(message.action==='image')reply(await image(message.jobId));
      else reply({state:'interface'});
    }catch{reply({state:'interface'});}})();return true;
  });
})();
