import {GAME_ORIGIN} from './protocol.js';
const $=id=>document.getElementById(id);
function show(state){$('status').textContent=state.status||'未连接';$('origin').value=(state.origin||GAME_ORIGIN)+'/';$('error').textContent=state.error||'';$('error').hidden=!state.error;}
show(await chrome.storage.local.get(['origin','status','error']));
$('start').onclick=async()=>{const b=$('start');b.disabled=true;try{show(await chrome.runtime.sendMessage({target:'tiankang-control',action:'start',origin:$('origin').value}));}finally{b.disabled=false;}};
$('pause').onclick=async()=>show(await chrome.runtime.sendMessage({target:'tiankang-control',action:'pause'}));
chrome.storage.onChanged.addListener(async(_changes,area)=>{if(area==='local')show(await chrome.storage.local.get(['origin','status','error']));});
