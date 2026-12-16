(() => {
  const prefix='/api/game/admin/image-browser';
  const allowed=new Set(['','/poll','/sent','/complete','/error']);
  window.addEventListener('message',event=>{
    const data=event.data;
    if(event.source!==window||event.origin!==location.origin||data?.target!=='tiankang-image-control'
      || !/^[a-f0-9-]{36}$/.test(data.requestId||'') || !['start','pause','status','confirm-not-sent'].includes(data.action))return;
    chrome.runtime.sendMessage({target:'tiankang-control',action:data.action,origin:location.origin}).then(result=>{
      window.postMessage({target:'tiankang-image-control-result',requestId:data.requestId,result},location.origin);
    }).catch(()=>window.postMessage({target:'tiankang-image-control-result',requestId:data.requestId,
      result:{ok:false,error:'请重新加载生图连接器并刷新本页。'}},location.origin));
  });
  chrome.runtime.onMessage.addListener((message,sender,reply)=>{
    if(sender.id!==chrome.runtime.id || message?.target!=='tiankang-game') return;
    if(!allowed.has(message.path)||!['GET','POST'].includes(message.method)) {reply({ok:false,status:400,error:'连接请求无效。'});return;}
    (async()=>{
      try {
        const response=await fetch(prefix+message.path,{method:message.method,credentials:'same-origin',cache:'no-store',
          headers:{'Content-Type':'application/json','X-Tiankang-Request':'1'},
          ...(message.method==='POST'?{body:JSON.stringify(message.payload)}:{})});
        const data=await response.json(); reply({ok:response.ok,status:response.status,data,error:data.error});
      } catch {reply({ok:false,status:0,error:'天康站点暂未连接。'});}
    })();
    return true;
  });
})();
