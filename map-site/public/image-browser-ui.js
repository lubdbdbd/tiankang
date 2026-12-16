import {createRequestId} from './request-id.js';

const pending=new Map();
export function imageBrowserControl(action){
  return new Promise((resolve,reject)=>{
    const requestId=createRequestId();
    const timer=setTimeout(()=>{pending.delete(requestId);reject(Error('请先加载生图连接器并刷新本页。'));},2500);
    pending.set(requestId,{resolve,reject,timer});
    window.postMessage({target:'tiankang-image-control',requestId,action},location.origin);
  });
}
window.addEventListener('message',event=>{
  const data=event.data;
  if(event.source!==window||event.origin!==location.origin||data?.target!=='tiankang-image-control-result')return;
  const item=pending.get(data.requestId);if(!item)return;
  pending.delete(data.requestId);clearTimeout(item.timer);
  data.result?.ok?item.resolve(data.result):item.reject(Error(data.result?.error||'生图连接暂不可用。'));
});
export async function loadImageBrowserStatus(request){
  const root=document.getElementById('admin-image-browser');if(!root)return;
  const value=await request('/api/game/admin/image-browser');
  root.querySelector('[data-image-status]').textContent=(value.paused?'已暂停':value.connected?'已连接':'未连接')+' · 等待 '+value.pending+' · 生成中 '+value.generating;
  const link=root.querySelector('[data-image-chat]');link.href=value.chatUrl;
  const error=root.querySelector('[data-image-error]');error.textContent=value.error||'';error.hidden=!value.error;
}
export function mountImageBrowserControls(request){
  const root=document.getElementById('admin-image-browser');if(!root)return;
  for(const button of root.querySelectorAll('[data-image-action]'))button.addEventListener('click',async()=>{
    button.disabled=true;
    try{
      const state=await imageBrowserControl(button.dataset.imageAction);
      root.querySelector('[data-image-confirm]').hidden=!/发送记录需要核对/.test(state.error||'');
      await loadImageBrowserStatus(request);
      if(state.error){const error=root.querySelector('[data-image-error]');error.textContent=state.error;error.hidden=false;}
    }catch(e){const error=root.querySelector('[data-image-error]');error.textContent=e.message;error.hidden=false;}
    finally{button.disabled=false;}
  });
}
